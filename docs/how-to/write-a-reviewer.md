# Write a reviewer

A reviewer reads a document and returns numbered points. There are two ways to make one: a persona file that tells a
model what to look for (no code), or a step plugin that checks the document with a program and reports
[findings](#findings-from-a-step).

**Where this is done.** Write a new reviewer in the content repo (or an org pack) and commit it. An existing persona
reviewer can be edited in the web app's **Settings**.

## A reviewer persona

A reviewer is a Markdown file in the workspace's personas folder: `personas/reviewers/<name>.md`. The file is the
reviewer's whole instruction. Write a new one in the content repo and commit it; an existing one can also be edited
in the web app's **Settings**. This one looks for padding:

```markdown
# Reviewer: plain language

You are an editor who cannot stand padding. You can tell within a paragraph whether the writer knew what they
wanted to say.

## What you care about

Short sentences, concrete words, no stock phrases. One idea per paragraph.

## How you answer

Number your points. Start each with a severity tag, [high], [medium] or [low], then quote the words you mean in
double quotes and say what is wrong. If nothing needs changing, say "No changes needed."
```

The answer format is what DocKitchen reads. A point starts a line with `1.`, `1)` or a bullet; the first
`[high]`, `[medium]` or `[low]` tag is its severity (no tag counts as medium); the first quoted phrase is where it
points; "No changes needed." alone means no points. High and medium points are the actionable ones; low points are shown but not applied.

List it in a template's review panel (templates are changed in the content repo, in git), or name it for one
round: from Claude Code, "have plain-language review it" (the `review` tool's `reviewers`).

### Header lines

A reviewer file may start with header lines, in any order, before its text:

| Line | Effect |
| --- | --- |
| `model: <string>` | This reviewer is called with that model (`anthropic:claude-sonnet-5-5` or a bare id). It beats the step's `model:` and every role default. |
| `sees-images: true` | The reviewer may open the document's image files, read-only. Needs a backend that can: `claude-cli` or `anthropic`, not `codex-cli`. |
| `web: true` | The reviewer may search and read the public web, for example to check facts. It gets no files and no shell. The document's text guides its searches, so leave it off for confidential documents. Needs the `claude-cli` backend. |
| `engine: <name>` | Run that built-in engine instead of a model (for example an AI-text detector). |

Without a `model:` line, a reviewer call uses the step's `model:`, then the `reviewer` role (a `models.reviewer` in
your user config or a workspace `defaults.models.reviewer`), then the document's default model. A review step added
directly follows your `models.reviewer`; a review step made by a loop or a branch records the document's default
model instead. See [connect a model](connect-a-model.md).

## Findings from a step

A step plugin can be a reviewer that needs no model: it checks a rule and reports what it found. It sends findings
in the findings contract, with `ctx.review`:

```python
from dockitchen import step_api


def check(doc: str, ctx: step_api.StepContext) -> str:
    findings = []
    if "TODO" in doc:
        findings.append({"target": "document", "severity": "high", "quote": "TODO",
                         "issue": "A TODO is left in the text.", "suggestion": "Finish it or remove it."})
    ctx.review({"reviewer": "todo-check", "verdict": "ok" if not findings else "1 TODO left",
                "findings": findings})
    return doc


if __name__ == "__main__":
    step_api.run(check)
```

The contract is `{reviewer, verdict, findings: [{target, severity, quote, issue, suggestion}]}`, every field a
string (`findings` a list). It is published as [findings.schema.json](../reference/schemas/findings.schema.json); the
engine checks each review against it and stops the step on a message that does not fit. The findings are written to
the run's `findings.json`. The step returns the document unchanged, so a checker never edits.

Package and register it as in [write a step](write-a-step.md), then run `dockitchen plugin check <name>`.
