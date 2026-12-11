"""Helpers the engine tests share: the sample document, the persona-aware fake backend, the fake writer's edits,
the CLI runner, and PERSONAS, the neutral persona fixtures (tests/fixtures/personas: an `acme` writer, reviewers,
judges, a rubric, illustrators). The fixtures that use them (`doc`, `sap`, `picks`, `cli`, `engine_env`) are in
conftest.py. Tests import this module as `engine_helpers` (pytest puts tests/ on sys.path)."""
from pathlib import Path

from dockitchen import backends
from dockitchen.backends.fake import FakeBackend
from dockitchen.engine import branches
from dockitchen.engine.cli import main
from dockitchen.engine.steps import Step, new_step_path, save_step

PERSONAS = Path(__file__).resolve().parent / "fixtures" / "personas"
V = branches.Version

SAMPLE = """<!-- t -->
# Profile a table in ten minutes

<!-- h:intro -->
## Introduction

<!-- p:p1 -->
Your partner’s CSV arrived broken — at 4pm.

<!-- h:intro.setup -->
### Setup

<!-- p:p2 -->
Line one mentions <!-- not a marker --> inline.
# not a heading because it is inside the paragraph block

<!-- img:hero placeholder -->
![A broken CSV in an inbox](pending)
*Caption: The file that broke Monday.*
"""


DOC = "demo"


FIRST = "<text># Title\n\n## Intro\n\nOne.\n\nTwo.</text>"  # ids t, h:intro, p1, p2


NAMES = ["Thesis", "Evidence", "Hook", "Ending", "Fairness", "Voice", "Craft"]


REVIEWERS = ["data-leader-buyer", "skeptical-data-engineer", "writing-editor"]


TITLES = {"data leader who buys": "data-leader-buyer",
          "skeptical data engineer": "skeptical-data-engineer",
          "writing editor": "writing-editor"}


DEFAULT_REVIEWS = {
    "skeptical-data-engineer": '1. [high] "CSV arrived broken" never says when it was caught.',
    "data-leader-buyer": '1. [medium] "CSV arrived broken" needs the cost to the team.\n'
                         '2. [low] "Setup" is a thin heading.',
    "writing-editor": '1. [low] "Setup" could be sharper.',
}


def add(doc, id, body="", **kw):
    st = Step(id=id, body=body, path=new_step_path(doc, id, kw["action"]), **kw)
    save_step(st)
    return st


def _between(text, a, b):
    return text.split(a, 1)[1].split(b, 1)[0]


def _letter(body):
    if "Also improve" in body:
        return "B"
    if "fewest changes" in body:
        return "C"
    return "A"


def append_to_p1(document, words):
    """The document with `words` added to the end of paragraph p1 (markers kept)."""
    lines = document.split("\n")
    i = lines.index("<!-- p:p1 -->") + 1
    lines[i] = lines[i] + " " + words
    return "\n".join(lines)


def fake(reviews=None, edits=None, winners=(), bonus=None, judge_fails=False,
         touch_p2=()):
    """A FakeBackend that answers by persona.

    reviews: reviewer name -> review text (default DEFAULT_REVIEWS).
    edits: candidate letter -> words it appends to p1 (default "Fix<L> came first...").
    winners: tokens the judge counts; the version with more of them wins, equal is a tie.
    bonus: token -> extra Thesis points the scorer gives a document containing it.
    touch_p2: letters whose candidate also rewrites the unflagged paragraph p2.
    """
    reviews = DEFAULT_REVIEWS if reviews is None else reviews
    edits = edits or {}
    bonus = bonus or {}

    def answer(system, user, model):
        head = system.split("\n", 1)[0]
        if head.startswith("# Reviewer:"):
            name = next(v for k, v in TITLES.items() if k in head.lower())
            text = reviews.get(name, "No changes needed.")
            return f"<text>\n{text}\n</text>"
        if head.startswith("# Scorer"):
            document = _between(user, "<document>", "</document>") if "<document>" in user else user
            scores = {n: 3 for n in NAMES}
            scores["Hook"] = 2
            for token, extra in bonus.items():
                if token in document:
                    scores["Thesis"] += extra
            return "<text>\n" + "\n".join(
                f"{n}: {s} | {'The opening is slow.' if n == 'Hook' else 'Fine.'}"
                for n, s in scores.items()) + "\n</text>"
        if head.startswith("# Judge"):
            if judge_fails:
                return "Both are good."
            a = _between(user, "<version-a>", "</version-a>")
            b = _between(user, "<version-b>", "</version-b>")
            ca = sum(a.count(t) for t in winners)
            cb = sum(b.count(t) for t in winners)
            w = "A" if ca > cb else "B" if cb > ca else "tie"
            return f"<text>\nWinner: {w}\nReason: Counted.\n</text>"
        # the writer: an apply-review candidate
        body = _between(user, "The points the author picked, which are your instructions:",
                        "Return the whole target")
        letter = _letter(body)
        document = _between(user, "<document>\n", "</document>")
        out = append_to_p1(document, edits.get(letter, f"Fix{letter} came first and the team saw it."))
        if letter in touch_p2:
            out = out.replace("Line one mentions", "Line two mentions")
        return f"<text>\n{out}</text>\nApplied every point."

    return FakeBackend(answer)


PICK = ['1. [high] "CSV arrived broken" never says when it was caught.']


FIX = "came first and the team saw it"     # what the fake writer appends to p1 on every apply


def run(capsys, *args):
    capsys.readouterr()
    code = main([str(a) for a in args])
    out = capsys.readouterr()
    return code, out.out + out.err


def use(monkeypatch, be):
    """The CLI builds its backend through backends.get_backend; hand it a callable fake."""
    monkeypatch.setattr(backends, "get_backend", lambda name=None: be)


def backend(**kw):
    """The persona-aware fake, plus a writer for revise steps (appends the instruction to p1) and a quiet health
    reviewer."""
    be = fake(**kw)
    real = be._responses

    def answer(system, user, model):
        if user.startswith("Revise one part"):
            instr = _between(user, "Comments from the author:\n\n", "\n\nReturn the whole").strip()
            document = _between(user, "<document>\n", "</document>")
            return f"<text>\n{append_to_p1(document, instr)}</text>\nDone."
        if system.startswith("# Reviewer: commercial health"):
            return "<text>\nNo changes needed.\n</text>"
        return real(system, user, model)

    be._responses = answer
    return be


def two():
    return [V("acme", "Acme", "Cut for data teams."),
            V("health", "Health", "Cut for health commercial leaders.")]
