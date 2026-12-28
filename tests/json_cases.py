"""The `--json` case table (Step 2.4): one argv per command, run on one prepared workspace, and the runner.

`build(base)` makes the workspace: conftest's `template_ws` content (personas, the `site` destination, the `post` and
`notes` templates, the fake backend), held by an org pack inside the workspace, plus a server-queue destination
`blog`, a named workspace in the user config, one document `alpha` with a run draft step, a test case made from it
and one pending publish request, all committed. `CASES` maps a command name to its argv on that workspace; `run_json` runs `python -m dockitchen`
in a child process (so a write to file descriptor 1 is seen) and returns (exit code, stdout, stderr). Later tasks add
their commands to `CASES`."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import yaml

DOC = "alpha"
DRAFT = "# A title\n\n## Intro\n\nSome words.\n\n## FAQ\n\nA question.\n"
REQUEST = "20261212-000000-blog.yaml"       # the pending request's file name (a fixed time, so the output is fixed)


@dataclass
class Fixture:
    root: Path              # the workspace
    docs: Path              # its documents folder
    home: Path              # $HOME (the user config lives under it)
    responses: Path         # the fake backend's answers: a JSON list
    env: dict = field(default_factory=dict)     # the variables a command runs with (also set in os.environ)


def environment(root: Path, home: Path, responses: Path) -> dict:
    """The variables every case runs with; the same as the test suite's autouse fixtures set."""
    return {"HOME": str(home), "USERPROFILE": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
            "DOCKITCHEN_CACHE": str(home / ".cache" / "dockitchen"), "DOCKITCHEN_WORKSPACE": str(root),
            "WRITER_BACKEND": "fake", "WRITER_FAKE_RESPONSES": str(responses),
            "DOCKITCHEN_USER": "pat", "WRITER_AUTO_REVIEW": "0", "WRITER_REQUIRE_TEMPLATE": "0",
            "WRITER_TEMPLATE_STEPS": "0",
            "DOCKITCHEN_PACKS_CI": "1"}     # no terminal here: a pack command's --yes is a CI job's (0.7)


UNSET = ("DOCKITCHEN_REQUESTED_BY", "GIT_DIR", "DOCKITCHEN_SYNC", "DOCKITCHEN_NOTIFY", "DOCKITCHEN_RESPECT_CLAIMS")


def run_json(argv: list[str], env: dict | None = None, cwd: Path | None = None) -> tuple[int, str, str]:
    """`python -m dockitchen <argv>` in a child process with os.environ (plus `env`): (exit code, stdout, stderr). The
    UNSET names are taken out of os.environ's part only: a case that needs one puts it in `env` itself."""
    full = {**{k: v for k, v in os.environ.items() if k not in UNSET}, **(env or {})}
    p = subprocess.run([sys.executable, "-m", "dockitchen", *[str(a) for a in argv]], cwd=cwd, env=full,
                       capture_output=True, text=True, encoding="utf-8")
    return p.returncode, p.stdout, p.stderr


def _must(argv: list[str], env: dict, cwd: Path) -> str:
    code, out, err = run_json(argv, env, cwd)
    if code != 0:
        raise AssertionError(f"dockitchen {' '.join(argv)} exited {code}:\n{out}{err}")
    return out


# a step with a fixed id (`dockitchen add` names a step by the time), made as conftest's tests make one
ADD_STEP = """import json, sys
from dockitchen.engine.steps import Step, new_step_path, save_step, set_current
doc, kw = sys.argv[1], json.loads(sys.argv[2])
save_step(Step(**kw, path=new_step_path(doc, kw["id"], kw["action"])))
set_current(doc, kw["id"])
"""


def add_step(f: Fixture, id: str, doc: str = DOC, **step) -> None:
    """Save step `id` of `doc` (Step's fields as keywords) and make it current."""
    subprocess.run([sys.executable, "-c", ADD_STEP, doc, json.dumps({"id": id, **step})], cwd=f.root, check=True,
                   env={**os.environ, **f.env})


def build(base: Path) -> Fixture:
    """Make the case workspace under `base` (an empty folder) and return it; os.environ is left alone."""
    base = base.resolve()       # macOS: /var is /private/var; the workspace root is always resolved
    home = base / "home"
    home.mkdir(parents=True)
    (home / ".gitconfig").write_text("[user]\n\tname = Test Person\n\temail = test@example.com\n"
                                     "[init]\n\tdefaultBranch = main\n")
    root = base / "ws"
    docs = root / "docs"
    pack = root / "org"         # the org pack inside the workspace holds the content: templates, personas, destinations
    (pack / "personas" / "writers" / "house").mkdir(parents=True)
    (pack / "personas" / "writers" / "house" / "SKILL.md").write_text("house voice\n")
    (pack / "personas" / "reviewers").mkdir(parents=True)
    (pack / "personas" / "reviewers" / "editor.md").write_text("an editor\n")
    (pack / "destinations").mkdir()
    (pack / "destinations" / "site.yaml").write_text(yaml.safe_dump(
        {"name": "site", "label": "Site", "runs": "site_draft", "how": "a file", "requires": ["section:faq"]}))
    (pack / "destinations" / "blog.yaml").write_text(yaml.safe_dump(
        {"name": "blog", "label": "Blog", "runs": "server-queue", "how": "site_draft"}))
    t = pack / "templates"
    (t / "post").mkdir(parents=True)
    (t / "schema.json").write_text(json.dumps({"type": "object", "$defs": {"destination": {"type": "object"}}}))
    (t / "post" / "template.yaml").write_text(yaml.safe_dump({
        "name": "post", "label": "Post", "description": "a post", "version": 1, "voice": "writers/house",
        "inputs": [{"key": "title", "label": "Title", "required": True}, {"key": "audience", "label": "Reader"}],
        "brief": "brief.md", "shape": {"required": ["section:faq"]},
        "steps": [{"id": "tidy", "label": "Tidy", "action": "revise", "body": "tidy.md", "calls": 1}],
        "review": {"panel": ["editor"]}, "destinations": ["site", "blog"]}, sort_keys=False))
    (t / "post" / "brief.md").write_text("# {title}\n\nA post for {audience}.\n")
    (t / "post" / "tidy.md").write_text("Tidy the post.\n")
    (t / "notes").mkdir()
    (t / "notes" / "template.yaml").write_text(yaml.safe_dump({
        "name": "notes", "label": "Notes", "version": 1, "voice": "writers/house",
        "inputs": [{"key": "sources", "label": "Sources", "type": "text", "required": True}],
        "brief": "brief.md"}, sort_keys=False))
    (t / "notes" / "brief.md").write_text("Notes from the sources.\n")
    docs.mkdir()
    (pack / "dockitchen.org.yaml").write_text("name: acme\n")
    (root / "dockitchen.workspace.yaml").write_text(yaml.safe_dump({"org": {"name": "acme", "path": "org"}}))
    (root / ".gitignore").write_text(".dockitchen/\ndocs/*/.state/\ndocs/*/current.*\ndocs/*/graph.md\n")
    responses = base / "responses.json"
    responses.write_text("[]")
    env = environment(root, home, responses)
    git = {**os.environ, **env}
    for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-q", "-m", "start")):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, env=git)
    _must(["workspace", "add", "cases", str(root)], env, root)
    _must(["new", DOC, "--template", "post", "--input", "title=A title", "--input", "audience=engineers"], env, root)
    f = Fixture(root=root, docs=docs, home=home, responses=responses, env=env)
    add_step(f, "s001", after="seed", action="draft", persona="writers/house", body="Draft it for engineers.\n")
    responses.write_text(json.dumps([f"<text>{DRAFT}</text>"]))
    _must(["run", DOC, "s001", "--no-review", "--no-steps"], env, root)
    responses.write_text("[]")                 # from here on a model call fails
    _must(["test", "post", "--add", DOC], env, root)
    made = Path(root / _must(["publish-queue", "request", DOC, "blog", "--by", "pat"], env, root).strip())
    req = yaml.safe_load(made.read_text())
    req["requested_at"] = "2026-12-12T00:00:00+00:00"
    (made.parent / REQUEST).write_text(yaml.safe_dump(req, sort_keys=False))
    made.unlink()
    for args in (("add", "-A"), ("commit", "-q", "-m", "a document, a test case and a request")):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, env=git)
    return f


# command name -> its argv on the case workspace (Fixture -> argv)
CASES: dict[str, Callable[[Fixture], list[str]]] = {
    "workspace": lambda f: ["workspace", "--json"],
    "workspace list": lambda f: ["workspace", "list", "--json"],
    "plugins": lambda f: ["plugins", "--json"],
    "org status": lambda f: ["org", "status", "--json"],
    "template list": lambda f: ["template", "list", "--json"],
    "template show": lambda f: ["template", "show", "post", "--json"],
    "check-replay": lambda f: ["check-replay", "--json"],
    "test": lambda f: ["test", "post", "--json"],
    "example suggest": lambda f: ["example", "suggest", "post", "--json"],
    "publish": lambda f: ["publish", "--pending", "--dry-run", "--json"],
    "publish-queue process": lambda f: ["publish-queue", "process", "--dry-run", "--json"],
}

def _json(argv: list[str], f: Fixture) -> dict:
    """The JSON object of a command a case runs first (it must exit 0)."""
    return json.loads(_must([*argv, "--json"], f.env, f.root))


def _run_case(f: Fixture) -> list[str]:
    f.responses.write_text(json.dumps([f"<text>{DRAFT}</text>"]))
    return ["run", DOC, "s001", "--fresh", "--no-review", "--no-steps", "--json"]


def _batch_case(f: Fixture) -> list[str]:
    rows = f.root.parent / "rows.csv"
    rows.write_text("doc,title\nbeta,Beta\n")
    return ["batch", "post", str(rows), "--yes", "--json"]


def _with_step(action: str, argv: list[str], **step) -> Callable[[Fixture], list[str]]:
    """A case on a step s002 after s001 (an edit of p1 unless `step` says otherwise)."""
    def case(f: Fixture) -> list[str]:
        add_step(f, "s002", after="s001", action=action, **step)
        return [*argv, "--json"]
    return case


PAGE = {"name": "page", "label": "Page", "runs": "server-queue", "how": "file",
        "settings": {"path": "out/{slug}.md"}}       # a queue destination with a bundled publisher (a publish works)


def add_page_destination(f: Fixture) -> None:
    (f.root / "org" / "destinations" / "page.yaml").write_text(yaml.safe_dump(PAGE, sort_keys=False))


def _publish_step_case(f: Fixture) -> list[str]:
    added = _json(["add", DOC, "publish", "--publisher", "file", "--set", "path=out/{slug}.md"], f)
    return ["publish", DOC, added["step"], "--json"]


def _publish_to_case(f: Fixture) -> list[str]:
    add_page_destination(f)
    return ["publish", DOC, "--to", "page", "--json"]


def _unpublish_case(f: Fixture) -> list[str]:
    """0.5.2: a document published to the bundled website destination, then unpublished from it."""
    (f.root / "site").mkdir(exist_ok=True)
    (f.root / "org" / "destinations" / "web.yaml").write_text(yaml.safe_dump(
        {"name": "web", "label": "Web", "runs": "local", "how": "website", "settings": {"date": "2026-12-20"}}))
    _json(["publish", DOC, "--to", "web"], f)
    return ["unpublish", DOC, "--from", "web", "--json"]


EDIT = {"scope": "paragraph", "target": "p1", "base": "0" * 64, "body": ""}

# the step-making commands (engine/stepcmd.py STEP_MAKING); `publish` keeps its --pending case above, its other two
# forms are PUBLISH_FORMS
def _add_image_case(f: Fixture) -> list[str]:
    img = f.root.parent / "chart.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    return ["add-image", DOC, "--target", "p1", "--file", str(img), "--alt", "A chart", "--json"]


MAKER = "acme-figure"      # the test image maker (tests/fixtures/steps_images/figure_step.py)


def add_image_maker(f: Fixture, doc: str = DOC) -> None:
    """Register the test image maker as a step plugin of the workspace and name it in `doc`'s template snapshot
    (`image_maker:`); other documents have none."""
    d = f.root / "plugins" / MAKER
    if not d.is_dir():
        d.mkdir(parents=True)
        src = Path(__file__).resolve().parent / "fixtures" / "steps_images" / "figure_step.py"
        (d / "figure_step.py").write_text(src.read_text())
        (d / "plugin.yaml").write_text(yaml.safe_dump({
            "name": MAKER, "api_version": 1, "kind": "step", "command": ["{python}", "figure_step.py"],
            "files": ["figure_step.py"], "timeout": 60, "max_calls": 2}, sort_keys=False))
        wf = f.root / "dockitchen.workspace.yaml"
        wdata = yaml.safe_load(wf.read_text()) or {}
        wdata.setdefault("plugins", {})[MAKER] = str(d / "plugin.yaml")
        wf.write_text(yaml.safe_dump(wdata, sort_keys=False))
    snap = f.docs / doc / "recipe" / "template" / "template.yaml"
    t = yaml.safe_load(snap.read_text())
    t["image_maker"] = MAKER
    snap.write_text(yaml.safe_dump(t, sort_keys=False))


def _remove_image_case(f: Fixture) -> list[str]:
    _json(_add_image_case(f)[:-1] + ["--where", "replace"], f)      # p1 is now an image
    return ["remove-image", DOC, "--target", "p1", "--json"]


def _remove_slot_case(f: Fixture) -> list[str]:
    step = _json(["add", DOC, "edit", "--scope", "paragraph", "--target", "p1", "--body",
                  "Some words. Here it is: [story needed: a real case]."], f)["step"]
    _json(["run", DOC, step], f)
    return ["remove-slot", DOC, "--target", "p1", "--json"]


def _revert_case(f: Fixture) -> list[str]:
    step = _json(["add", DOC, "edit", "--scope", "paragraph", "--target", "p1", "--body", "Other words."], f)["step"]
    _json(["run", DOC, step], f)
    return ["revert", DOC, step, "--all", "--json"]


def _make_image_case(f: Fixture) -> list[str]:
    add_image_maker(f)
    return ["make-image", DOC, "--target", "p1", "--body", "A bar chart of sales", "--json"]


CASES.update({
    "make-image": _make_image_case,
    "remove-image": _remove_image_case,
    "remove-slot": _remove_slot_case,
    "revert": _revert_case,
    "attribute": lambda f: ["attribute", DOC, "s001", "--after-job", "--json"],     # off: nothing to match
    "new": lambda f: ["new", "beta", "--template", "post", "--input", "title=Beta", "--json"],
    "add": lambda f: ["add", DOC, "revise", "--body", "Shorter.", "--json"],
    "run": _run_case,
    "replay": lambda f: ["replay", DOC, "s001", "--json"],
    "improve": lambda f: ["improve", DOC, "s001", "--json"],
    "loop": lambda f: ["loop", DOC, "s001", "--until", "no_high_points", "--json"],
    "branch": lambda f: ["branch", DOC, "s001", "--version", "a: Shorter.", "--version", "b: Longer.", "--json"],
    "again": lambda f: ["again", DOC, "gamma", "--input", "title=Gamma", "--json"],
    "batch": _batch_case,
    "checkout": lambda f: ["checkout", DOC, "seed", "--json"],
    "add-image": _add_image_case,
    "drop": _with_step("revise", ["drop", DOC, "s002"], persona="writers/house", body="Shorter.\n"),
    "keep-edit": _with_step("edit", ["keep-edit", DOC, "s002"], **EDIT),
    "retarget": _with_step("edit", ["retarget", DOC, "s002", "p2"], **EDIT),
    "unpublish": _unpublish_case,
    "edit-to-revise": _with_step("edit", ["edit-to-revise", DOC, "s002", "--body", "Say it shorter."], **EDIT),
    "prune": lambda f: ["prune", DOC, "s001", "--json"],
    "delete": lambda f: ["delete", DOC, "--yes", "--json"],
})

REVIEW = "s002"


def add_review(f: Fixture) -> str:
    """A review step s002 after s001 with a run (one fake review), and a meta-reviewer persona: its id."""
    add_step(f, REVIEW, after="s001", action="review", reviewers=["editor"])
    f.responses.write_text(json.dumps(["<text>1. [high] Cut the intro.</text>"]))
    _must(["run", DOC, REVIEW, "--no-meta"], f.env, f.root)
    (f.root / "org" / "personas" / "judges").mkdir(exist_ok=True)
    (f.root / "org" / "personas" / "judges" / "meta-reviewer.md").write_text("a meta-reviewer\n")
    f.responses.write_text(json.dumps(["## Apply\n1. Cut the intro.\n## Rejected\n"]))
    return REVIEW


def _meta_review_case(f: Fixture) -> list[str]:
    return ["meta-review", DOC, add_review(f), "--json"]


def _think_case(f: Fixture) -> list[str]:
    notes = f.root.parent / "think-notes.md"
    notes.write_text("Working title: Green and wrong\n\nTests passed. The dashboard was wrong.\n")
    f.responses.write_text(json.dumps([json.dumps({"items": ["Intro", "What broke", "What we changed", "FAQ"]})]))
    return ["think", "outline", f"--notes-file={notes}", "--template=post", "--json"]


def _repick_case(f: Fixture) -> list[str]:
    return ["template", "repick", DOC, add_review(f), "--json"]


def _apply_edit_case(f: Fixture) -> list[str]:
    rec = f.root.parent / "edit.json"
    rec.write_text(json.dumps({"action": "save", "template": "post", "base_version": 1, "by": "pat",
                               "parts": {"rules": ["Be brief."]}}))
    return ["template", "apply-edit", "--record", str(rec), "--no-rebuild", "--json"]


def _example_remove_case(f: Fixture) -> list[str]:
    _must(["example", "add", "post", DOC], f.env, f.root)
    return ["example", "remove", "post", DOC, "--json"]


FAKE_PANDOC = """import sys
out = sys.argv[sys.argv.index("-o") + 1]
open(out, "wb").write(b"a docx")
"""


def _gdoc_case(f: Fixture) -> list[str]:
    """pandoc may be missing (CI): a fake one on PATH writes the .docx."""
    bin_dir = f.root.parent / "bin"
    bin_dir.mkdir(exist_ok=True)
    if os.name == "nt":
        (bin_dir / "pandoc.py").write_text(FAKE_PANDOC)
        (bin_dir / "pandoc.bat").write_text(f'@"{sys.executable}" "%~dp0pandoc.py" %*\n')
    else:
        (bin_dir / "pandoc").write_text(f"#!{sys.executable}\n" + FAKE_PANDOC)
        (bin_dir / "pandoc").chmod(0o755)
    f.env["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
    return ["gdoc-export", DOC, "--json"]


def _leaks_case(f: Fixture) -> list[str]:
    words = f.root.parent / "words.txt"
    words.write_text("z[e]bra\n")
    (f.root / "notes.md").write_text("# Notes\n\nA zebra here.\n")
    subprocess.run(["git", "add", "notes.md"], cwd=f.root, check=True, capture_output=True, env={**os.environ, **f.env})
    return ["leaks", str(f.root), "--words-file", str(words), "--json"]


def _pack_check_case(f: Fixture) -> list[str]:
    """0.7 (P10): a small pack folder with one reviewer and a stray script, so the check has a problem (exit 1)."""
    d = f.root.parent / "seo-pack"
    (d / "personas" / "reviewers").mkdir(parents=True)
    (d / "dockitchen.pack.yaml").write_text("format: 1\nname: seo\nsummary: An SEO reviewer.\nlicence: CC-BY-4.0\n"
                                            "maintainer: test-person\nrequires: dockitchen >=0.6\n"
                                            "contents:\n  reviewers: [seo-editor]\n")
    (d / "personas" / "reviewers" / "seo-editor.md").write_text("You review for search.\n")
    (d / "run.py").write_text("print('no')\n")
    return ["pack", "check", str(d), "--json"]


def _no_words(f: Fixture) -> str:
    """An empty leak-words file: the pack cases run only the built-in patterns, whatever $DOCKITCHEN_LEAK_WORDS holds."""
    w = f.root.parent / "no-words.txt"
    w.write_text("# none\n")
    return str(w)


def _pack_new_case(f: Fixture) -> list[str]:
    """0.7 (P11): a pack from the case workspace's voice, reviewer and template; a dry run (nothing saved)."""
    return ["pack", "new", "cases-pack", "--from", "voices/house", "reviewers/editor", "templates/post",
            "--maintainer", "test-person", "--words-file", _no_words(f), "--dry-run", "--json"]


def _pack_share_case(f: Fixture) -> list[str]:
    """0.7 (P11): the pack made, then shared to a local bare repo (never a real host) with its index entry."""
    _must(["pack", "new", "cases-pack", "--from", "reviewers/editor", "--maintainer", "test-person",
           "--words-file", _no_words(f)], f.env, f.root)
    bare = f.root.parent / "cases-pack.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, capture_output=True)
    return ["pack", "share", "cases-pack", "--repo", str(bare), "--list", "--contact", "https://example.com/test-person",
            "--words-file", _no_words(f), "--json"]


def _search_case(f: Fixture) -> list[str]:
    """0.7 (P12): a local index repo listing one plugin stands in for the public index (no network)."""
    work = f.root.parent / "index-work"
    (work / "entries").mkdir(parents=True)
    (work / "dockitchen.index.yaml").write_text("index_version: 1\nname: public\n")
    (work / "entries" / "ghost.yaml").write_text(
        "kind: plugin\nname: ghost\nsummary: Publish to Ghost as a draft.\nlicence: Apache-2.0\n"
        "maintainer: test-person\ncontact: https://example.com/ghost\npackage: dockitchen-ghost\n"
        "source: https://example.com/dockitchen-ghost\nplugin_kinds: [destination]\n")
    git = ["git", "-C", str(work)]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", "i"], check=True)
    f.env["DOCKITCHEN_PUBLIC_INDEX"] = str(work)
    return ["search", "ghost", "--json"]


def _pack_repo(f: Fixture, *tags: str) -> Path:
    """0.7 (P13): a local bare repo holding the `seo` pack, one commit per tag (the reviewer's text changes)."""
    work = f.root.parent / "seo-src"
    (work / "personas" / "reviewers").mkdir(parents=True)
    (work / "dockitchen.pack.yaml").write_text("format: 1\nname: seo\nsummary: An SEO reviewer.\nlicence: CC-BY-4.0\n"
                                               "maintainer: test-person\nrequires: dockitchen >=0.6\n"
                                               "contents:\n  reviewers: [seo-editor]\n")
    env = {**os.environ, **f.env}
    git = lambda *a, cwd=work: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, env=env)  # noqa: E731
    git("init", "-q", "-b", "main")
    for tag in tags or ("v1",):
        (work / "personas" / "reviewers" / "seo-editor.md").write_text(f"You review for search ({tag}).\n")
        git("add", "-A")
        git("commit", "-qm", tag)
        git("tag", tag)
    bare = f.root.parent / "seo.git"
    git("clone", "-q", "--bare", str(work), str(bare), cwd=f.root.parent)
    return bare


def _pack_added(f: Fixture, *tags: str) -> Path:
    repo = _pack_repo(f, *tags)
    _must(["pack", "add", str(repo), "--ref", "v1", "--yes"], f.env, f.root)
    return repo


def _pack_use_case(f: Fixture) -> list[str]:
    """The case document holds an older copy of the pack's reviewer: `pack use` takes the installed one."""
    _pack_added(f)
    snap = f.docs / DOC / "recipe" / "packs" / "seo" / "personas" / "reviewers"
    snap.mkdir(parents=True)
    (snap / "seo-editor.md").write_text("an older copy\n")
    return ["pack", "use", DOC, "seo", "--yes", "--json"]


def _pack_request_id(f: Fixture) -> str:
    return _json(["pack", "request", "add", str(_pack_repo(f))], f)["request"]["id"]


def _check_writer_case(f: Fixture) -> list[str]:
    """Step 2.6, Task 35: the document is a team document and an unsigned commit changes its seed, so the range has
    one finding (warn-only: exit 0)."""
    ws = f.root / "dockitchen.workspace.yaml"
    data = yaml.safe_load(ws.read_text()) or {}
    data["team_documents"] = [DOC]
    ws.write_text(yaml.safe_dump(data))
    seed = f.docs / DOC / "recipe" / "seed.md"
    seed.write_text(seed.read_text() + "\nOne more line.\n")
    git = {**os.environ, **f.env}
    for args in (("add", "-A"), ("commit", "-q", "-m", "an unsigned change to a team document")):
        subprocess.run(["git", *args], cwd=f.root, check=True, capture_output=True, env=git)
    return ["check-writer", "--base", "HEAD~1", "--head", "HEAD", "--json"]


def _site(f: Fixture) -> None:
    (f.root / "site").mkdir(exist_ok=True)
    (f.root / "site" / "index.md").write_text("---\ntitle: Home\n---\nHello.\n")


def _site_build_case(f: Fixture) -> list[str]:
    _site(f)
    return ["site", "build", "--out", str(f.root.parent / "out"), "--json"]


def _site_check_case(f: Fixture) -> list[str]:
    _site(f)
    return ["site", "check", "--json"]


def _set_inputs_case(f: Fixture) -> list[str]:
    path = f.root.parent / "inputs.yaml"
    path.write_text("audience: data engineers\n")
    return ["set-inputs", DOC, "--inputs-file", str(path), "--json"]


def _commit_case(f: Fixture) -> list[str]:
    (f.root / "note.md").write_text("a note\n")
    return ["commit", "-m", "A note", "note.md", "--json"]


# every other command (Task 3): each prints the envelope plus its own keys
CASES.update({
    "status": lambda f: ["status", DOC, "--json"],
    "diff": lambda f: ["diff", DOC, "s001", "--json"],
    "graph": lambda f: ["graph", DOC, "--json"],
    "locks seed": lambda f: ["locks", "seed", DOC, "--json"],
    "docs": lambda f: ["docs", "--json"],
    "template adopt": lambda f: ["template", "adopt", DOC, "post", "--switch", "--json"],
    "template backfill": lambda f: ["template", "backfill", "--plan", "--csv", str(f.root.parent / "plan.csv"),
                                    "--json"],
    "template apply-edit": _apply_edit_case,
    "template repick": _repick_case,
    "template diff": lambda f: ["template", "diff", DOC, "--json"],
    "template upgrade": lambda f: ["template", "upgrade", DOC, "--json"],
    "set-inputs": _set_inputs_case,
    "template rule": lambda f: ["template", "rule", "add", "post", "Be brief.", "--no-rebuild", "--json"],
    "check-shape": lambda f: ["check-shape", DOC, "--json"],
    "canvases": lambda f: ["canvases", "rebuild", "--doc", DOC, "--json"],
    "migrate": lambda f: ["migrate", "--dry-run", "--json"],
    "save-template": lambda f: ["save-template", DOC, "post-two", "--json"],
    "example add": lambda f: ["example", "add", "post", DOC, "--json"],
    "example remove": _example_remove_case,
    "ci": lambda f: ["ci", "--since", "HEAD", "--json"],
    "canvas": lambda f: ["canvas", DOC, "--json"],
    "library": lambda f: ["library", "--json"],
    "publish-queue request": lambda f: ["publish-queue", "request", DOC, "blog", "--by", "pat", "--json"],
    "meta-review": _meta_review_case,
    "think": _think_case,
    "review-points": lambda f: ["review-points", DOC, add_review(f), "--json"],
    "gdoc-export": _gdoc_case,
    "leaks": _leaks_case,
    "site build": _site_build_case,
    "site check": _site_check_case,
    "site workflow": lambda f: ["site", "workflow", "--json"],
    "view": lambda f: ["view", DOC, "--json"],
    "init": lambda f: ["init", str(f.root.parent / "fresh"), "--name", "fresh", "--json"],
    "clone": lambda f: ["clone", str(f.root), str(f.root.parent / "copy"), "--name", "copy", "--json"],
    "connect git": lambda f: ["connect", "git", "--path", str(f.root), "--name", "again", "--json"],
    "connect model": lambda f: ["connect", "model", "--json"],
    "commit": _commit_case,
    "org fetch": lambda f: ["org", "fetch", "--json"],
    "org update": lambda f: ["org", "update", "--json"],
    "doctor": lambda f: ["doctor", "--json"],
    "workspace add": lambda f: ["workspace", "add", "other", str(f.root), "--json"],
    "workspace use": lambda f: ["workspace", "use", "cases", "--json"],
    "workspace remove": lambda f: ["workspace", "remove", "cases", "--json"],
    "plugin check": lambda f: ["plugin", "check", "file", "--json"],
    # 0.7 P4: a fresh folder each run (a second run into the same one is refused)
    "plugin new": lambda f: ["plugin", "new", "step", "json-case", "--dir",
                             tempfile.mkdtemp(prefix="plugin-new-", dir=f.home), "--json"],
    "pack check": _pack_check_case,
    "pack new": _pack_new_case,
    "pack share": _pack_share_case,
    "search": _search_case,
    "pack add": lambda f: ["pack", "add", str(_pack_repo(f)), "--yes", "--json"],
    "pack update": lambda f: (_pack_added(f, "v1", "v2"), ["pack", "update", "--yes", "--json"])[1],
    "pack remove": lambda f: (_pack_added(f), ["pack", "remove", "seo", "--yes", "--json"])[1],
    "pack list": lambda f: (_pack_added(f), ["pack", "list", "--json"])[1],
    "pack use": _pack_use_case,
    "pack request": lambda f: ["pack", "request", "add", str(_pack_repo(f)), "--json"],
    "pack approve": lambda f: ["pack", "approve", _pack_request_id(f), "--yes", "--json"],
    "pack decline": lambda f: ["pack", "decline", _pack_request_id(f), "--json"],
    "github-action": lambda f: ["github-action", "publish", "--dry-run", "--json"],
})

def add_comment(f: Fixture, *extra: str) -> str:
    """Add a comment on the case document (committed): its id."""
    return _json(["comment", "add", DOC, "--body", "Cut the intro, @sam.", *extra], f)["comment"]["id"]


def _comment_list_case(f: Fixture) -> list[str]:
    add_comment(f)
    add_comment(f, "--request", "--assign", "sam", "--due", "2026-12-24")
    return ["comment", "list", "--json"]


# comments and requests (Task 5)
CASES.update({
    "comment add": lambda f: ["comment", "add", DOC, "--body", "Cut the intro.\nIt is slow.", "--target", "p1",
                              "--json"],
    "comment list": _comment_list_case,
    "comment resolve": lambda f: ["comment", "resolve", DOC, add_comment(f), "--note", "Done.", "--json"],
    "comment reply": lambda f: ["comment", "reply", DOC, add_comment(f), "--body", "Agreed.", "--json"],
    "comment reopen": lambda f: _comment_reopen_case(f),
})


def _comment_reopen_case(f: Fixture) -> list[str]:
    """0.6.2: "Try again…" on a resolved comment."""
    cid = add_comment(f)
    _json(["comment", "resolve", DOC, cid], f)
    return ["comment", "reopen", DOC, cid, "--hint", "Keep the first sentence.", "--json"]

def _human_review_case(f: Fixture) -> list[str]:
    """0.7: sam asks pat for a review of `blog`, and pat (the case's person) accepts the version read, as the web app
    on a team server runs it (off one nobody answers). It makes a step, so the step line and `path` follow."""
    out = _must(["comment", "add", DOC, "--body", "Please read it.", "--request", "--assign", "pat", "--review",
                 "--to", "blog", "--set", "slug=alpha", "--json"], {**f.env, "DOCKITCHEN_USER": "sam"}, f.root)
    cid = json.loads(out)["comment"]["id"]
    # a team server's child: neither laptop nor single-user, whatever a server another test started left in os.environ
    f.env.update({"DOCKITCHEN_SERVER": "1", "DOCKITCHEN_REQUESTED_BY": "Pat <pat@example.org> (app)",
                  "DOCKITCHEN_LAPTOP": "", "DOCKITCHEN_SINGLE_USER": ""})
    return ["human-review", DOC, cid, "accept", "--version", "s001", "--json"]


CASES["human-review"] = _human_review_case


def _claims_case(f: Fixture) -> list[str]:
    _json(["claim", DOC, "--note", "Rewriting the intro."], f)
    return ["claims", "--json"]


def _unclaim_case(f: Fixture) -> list[str]:
    _json(["claim", DOC], f)
    return ["unclaim", DOC, "--json"]


# claims (Task 6)
CASES.update({
    "claim": lambda f: ["claim", DOC, "--note", "Rewriting the intro.", "--hours", "2", "--json"],
    "unclaim": _unclaim_case,
    "claims": _claims_case,
})

# Step 2.5's commands: each task replaces only its own anchor line
CASES.update({
    # `sync` needs a remote: the lambda gives the case workspace a local bare one (idempotent), then runs `sync --pull`
    "sync": lambda f: [[subprocess.run(a, cwd=cwd, env={**os.environ, **f.env}, capture_output=True, check=ck)
                        for a, cwd, ck in (
                            (["git", "init", "-q", "--bare", "remote.git"], f.root.parent, True),
                            (["git", "remote", "add", "origin", str(f.root.parent / "remote.git")], f.root, False),
                            (["git", "push", "-q", "-u", "origin", "main"], f.root, True))],
                       ["sync", "--pull", "--json"]][1],


    # 2.5 Task 7: a lost job (its worker gone mid-job, written by hand) is cancelled; nothing of it is left to drop
    "job cancel": lambda f: ["job", "cancel", subprocess.run(
        [sys.executable, "-c", "import json, sys\nfrom pathlib import Path\nfrom dockitchen import jobs\n"
         "root = Path(sys.argv[1]); job = jobs.new_id(); d = jobs.ensure_dir(root) / job; d.mkdir()\n"
         "(d / 'log.txt').write_text('')\n"
         "(d / 'job.json').write_text(json.dumps({'id': job, 'tool': 'draft', 'doc': 'alpha', 'calls': [['status', "
         "'alpha']], 'status': 'running', 'pid': None, 'started_at': '2026-12-13T10:00:00+00:00', 'workspace': "
         "str(root), 'locked': True}))\nprint(job)", str(f.root)],
        cwd=f.root, check=True, capture_output=True, text=True, env={**os.environ, **f.env}).stdout.strip(), "--json"],


    # a python file to approve: written under the ignored state folder, so the workspace stays clean
    "trust list": lambda f: ["trust", "list", "--json"],
    "trust approve": lambda f: ["trust", "approve", [(f.root / ".dockitchen").mkdir(exist_ok=True),
                                                     (f.root / ".dockitchen" / "step.py").write_text("def run(d, t, n, c):\n    return d\n"),
                                                     str(f.root / ".dockitchen" / "step.py")][2], "--yes", "--json"],
    "trust forget": lambda f: ["trust", "forget", json.loads(_must(CASES["trust approve"](f), f.env, f.root))[
                               "approved"][0]["sha256"], "--json"],


    "audit": lambda f: ["audit", "--json"],
    "check-writer": _check_writer_case,
})

# `publish`'s step-making forms: a publish step, and --to a destination (both validate publish.json)
PUBLISH_FORMS: dict[str, Callable[[Fixture], list[str]]] = {
    "publish step": _publish_step_case,
    "publish --to": _publish_to_case,
}

# natives that printed JSON without a flag before 2.4 (and took none): their goldens were recorded without --json
FLAG_DROPPED = ("publish-queue process",)

# the commands whose --json output was there before Step 2.4: pinned byte for byte (tests/fixtures/json_golden/)
NATIVE_CASES = ("workspace", "workspace list", "plugins", "org status", "template list", "template show",
                "check-replay", "test", "example suggest", "publish", "publish-queue process")


def neutral(text: str, f: Fixture) -> str:
    """The output with this machine's folders and the version replaced: <ROOT>, <HOME>, <VERSION>."""
    from dockitchen import __version__
    for path, mark in ((f.root, "<ROOT>"), (f.home, "<HOME>")):
        for p in sorted({str(path), str(path.resolve())}, key=len, reverse=True):
            text = text.replace(json.dumps(p)[1:-1], mark).replace(p, mark)
    if os.name == "nt":     # a path under them in Windows' form (JSON-escaped or not) reads as the golden's "/"
        text = re.sub(r'(<ROOT>|<HOME>)([^"\n]*)', lambda m: m[1] + m[2].replace("\\\\", "/").replace("\\", "/"), text)
    return text.replace(__version__, "<VERSION>")


# a background job (Task 9), started and waited for in a child process with the case's variables
FINISHED_JOB = """import sys, time
from pathlib import Path
from dockitchen import jobs
root = Path(sys.argv[1])
job = jobs.start(root, "status", "alpha", [["status", "alpha"]])["job"]
end = time.monotonic() + 120
while jobs.status(job, root)["status"] == "running" and time.monotonic() < end:
    time.sleep(0.1)
print(job)
"""


def finished_job(f: Fixture) -> str:
    """A job that ran `status alpha` to the end: its id."""
    p = subprocess.run([sys.executable, "-c", FINISHED_JOB, str(f.root)], cwd=f.root, check=True,
                       capture_output=True, text=True, env={**os.environ, **f.env})
    return p.stdout.strip()


def _job_list_case(f: Fixture) -> list[str]:
    finished_job(f)
    return ["job", "list", "--json"]


CASES.update({
    "job list": _job_list_case,
    "job status": lambda f: ["job", "status", finished_job(f), "--json"],
    "job result": lambda f: ["job", "result", finished_job(f), "--json"],
})
