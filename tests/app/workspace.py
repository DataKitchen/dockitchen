"""The workspace the browser tests open: `json_cases.build` (the `alpha` document, the `post` and `notes` templates, the
fake backend) plus five documents, one per state the app shows. Everything runs on the fake backend."""
from __future__ import annotations

import json
import os
import subprocess

import json_cases as jc

DRAFT = f"<text>{jc.DRAFT}</text>"

STATES = ("brief-only", "draft-ready", "waiting-picks", "two-versions", "published")


class Fixture(jc.Fixture):
    """`json_cases.Fixture` plus `docs_by_state` (state name -> document name) and the picks review's step."""
    docs_by_state: dict[str, str]
    review_step: str


def _js(f: jc.Fixture, *argv: str) -> dict:
    code, out, err = jc.run_json([*argv, "--json"], f.env, f.root)
    assert code in (0, 1), (argv, out, err)
    return json.loads(out)


def _answers(f: jc.Fixture, *texts: str) -> None:
    f.responses.write_text(json.dumps(list(texts)))


def _drafted(f: jc.Fixture, doc: str) -> None:
    _js(f, "new", doc, "--template", "post", "--input", f"title={doc}", "--input", "audience=engineers")
    jc.add_step(f, "s001", doc=doc, after="seed", action="draft", persona="writers/house", body="Draft.\n")
    _answers(f, DRAFT)
    _js(f, "run", doc, "s001", "--no-review", "--no-steps")


EXPECTED = {"brief-only": "brief", "draft-ready": "draft", "waiting-picks": "picks", "two-versions": "versions",
            "published": "published"}


def assert_states(proc, ws: "Fixture") -> None:
    """Each `docs_by_state` document is in its named state, as the running app's `/api/docs/{doc}/state` says."""
    import http.client
    port = int(proc.url.rsplit(":", 1)[1])
    token = proc.link.split("?t=", 1)[1]
    cookie = {"Cookie": f"dk_{port}={token}"}
    for state, doc in ws.docs_by_state.items():
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            conn.request("GET", f"/api/docs/{doc}/state", headers=cookie)
            r = conn.getresponse()
            body = json.loads(r.read())
        finally:
            conn.close()
        assert r.status == 200 and body["key"] == EXPECTED[state], (state, doc, r.status, body)


def build_app_ws(base) -> Fixture:
    """Build the workspace under `base` (an empty folder). The `docs_by_state` names are the states' own words."""
    f = jc.build(base)
    jc.add_page_destination(f)
    judges = f.root / "org" / "personas" / "judges"
    judges.mkdir(exist_ok=True)
    (judges / "meta-reviewer.md").write_text("a meta-reviewer\n")
    names = dict(zip(STATES, STATES))
    _js(f, "new", names["brief-only"], "--template", "post", "--input", "title=Brief only")
    _drafted(f, names["draft-ready"])
    _drafted(f, names["waiting-picks"])
    doc = names["waiting-picks"]
    step = _js(f, "add", doc, "review", "--reviewers", "editor")["step"]
    _answers(f, "<text>1. [high] Cut the intro.\n2. [low] Add a link.</text>")
    _js(f, "run", doc, step, "--no-meta")
    _answers(f, "## Apply\n1. [editor 1] Cut the intro.\n2. [editor 2] Add a link.\n## Rejected\n")
    _js(f, "meta-review", doc, step)
    _drafted(f, names["two-versions"])
    _answers(f, DRAFT, DRAFT)
    _js(f, "branch", names["two-versions"], "s001", "--version", "a: Shorter.", "--version", "b: Longer.",
        "--then", "none", "--yes")
    _drafted(f, names["published"])
    _js(f, "publish", names["published"], "--to", "page")
    f.responses.write_text("[]")
    env = {**os.environ, **f.env}
    for args in (("add", "-A"), ("commit", "-q", "-m", "documents by state")):
        subprocess.run(["git", *args], cwd=f.root, check=True, capture_output=True, env=env)
    out = Fixture(root=f.root, docs=f.docs, home=f.home, responses=f.responses, env=f.env)
    out.docs_by_state = names
    out.review_step = step
    return out
