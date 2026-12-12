"""Step 2.4, Task 3: `dockitchen docs [--json]` lists the workspace's documents (Design call 14), and the new `--json`
keys carry the values the human output shows. `connect model --json` and `doctor --json` never show a model key."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import jsonschema
import pytest
import yaml

import json_cases
from dockitchen import __version__
from test_json_schemas import schema_of


@pytest.fixture
def case_ws(tmp_path):
    return json_cases.build(tmp_path)


def _publish(f, *targets: str) -> None:
    (f.docs / json_cases.DOC / "published.json").write_text(json.dumps(
        {t: {"step": "s001", "at": "2026-12-12T00:00+00:00"} for t in targets}))


def test_docs_lists_documents(case_ws):
    json_cases.run_json(["new", "beta"], case_ws.env, case_ws.root)        # no template
    _publish(case_ws, "site", "site@short", "gdoc")
    code, out, err = json_cases.run_json(["docs"], case_ws.env, case_ws.root)
    assert code == 0, err
    assert out.splitlines() == [
        "alpha  post  main s001  current s001  published gdoc, site",
        "beta  (no template)  main seed  current seed",
    ]


def test_docs_json(case_ws):
    _publish(case_ws, "site")
    json_cases.run_json(["checkout", json_cases.DOC, "seed"], case_ws.env, case_ws.root)    # this person moves; main stays
    code, out, err = json_cases.run_json(["docs", "--json"], case_ws.env, case_ws.root)
    assert code == 0, err
    obj = json.loads(out)
    jsonschema.validate(obj, schema_of("docs"))
    assert obj["documents"] == [{"name": "alpha", "template": "post", "main": "s001", "current": "seed",
                                 "published": ["site"], "claimed_by": None}]
    assert obj["lines"] == ["alpha  post  main s001  current seed  published site"]


def test_docs_with_no_documents(tmp_path):
    f = json_cases.build(tmp_path)
    json_cases.run_json(["delete", json_cases.DOC, "--yes"], f.env, f.root)
    code, out, _ = json_cases.run_json(["docs", "--json"], f.env, f.root)
    obj = json.loads(out)
    assert code == 0 and obj["documents"] == [] and obj["lines"][0].startswith("no documents yet")


def test_docs_writes_nothing(case_ws):
    before = subprocess.run(["git", "status", "--porcelain", "--ignored"], cwd=case_ws.root, capture_output=True,
                            text=True).stdout
    assert json_cases.run_json(["docs"], case_ws.env, case_ws.root)[0] == 0
    after = subprocess.run(["git", "status", "--porcelain", "--ignored"], cwd=case_ws.root, capture_output=True,
                           text=True).stdout
    assert after == before


def _obj(f, name: str) -> dict:
    code, out, err = json_cases.run_json(json_cases.CASES[name](f), f.env, f.root)
    assert code in (0, 1), out + err
    return json.loads(out)


def test_status_keys(case_ws):
    obj = _obj(case_ws, "status")
    assert (obj["doc"], obj["current"], obj["main"], obj["placeholders"], obj["problems"]) == \
        ("alpha", "s001", "s001", [], [])
    assert obj["steps"] == [{"id": "s001", "after": "seed", "action": "draft", "scope": "document", "target": None,
                             "current": True, "stale": False, "unreproducible": False, "ran": True}]


def test_leaks_hits(case_ws):
    obj = _obj(case_ws, "leaks")
    assert obj["code"] == 1
    assert obj["hits"] == [{"path": "notes.md", "line": 3, "word": "zebra"}]
    assert "z[e]bra" not in json.dumps(obj)            # the words themselves are never shown


def test_publish_queue_request_keys(case_ws):
    obj = _obj(case_ws, "publish-queue request")
    req = yaml.safe_load((case_ws.root / obj["file"]).read_text())
    assert obj["file"].startswith("docs/alpha/publish_requests/") and obj["file"].endswith("-blog.yaml")
    assert (obj["doc"], obj["target"], obj["step"], obj["doc_sha"]) == \
        ("alpha", "blog", "s001", req["doc_sha"])
    assert obj["saved_with"] == req["saved_with"] == f"dockitchen {__version__}"


@pytest.mark.parametrize("name, keys", [
    ("diff", {"a": "s001", "b": None}),
    ("check-shape", {"doc": "alpha", "step": "s001", "problems": []}),
    ("example add", {"template": "post", "doc": "alpha", "version": 2, "examples": ["alpha"]}),
    ("org fetch", {"rev": None}),
    ("workspace remove", {"name": "cases"}),
    ("plugin check", {"name": "file", "problems": []}),
    ("github-action", {"mode": "publish", "code": 0}),
    ("site check", {"ok": [], "problems": [], "unchecked": ["site/index.md"]}),
    ("site build", {"pages": 1}),
    ("ci", {"items": [], "pr": None}),
    ("meta-review", {"picks": ["1. Cut the intro."]}),
])
def test_json_keys_carry_values(case_ws, name, keys):
    obj = _obj(case_ws, name)
    assert {k: obj[k] for k in keys} == keys


def test_commit_and_workspace_keys(case_ws):
    obj = _obj(case_ws, "commit")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=case_ws.root, capture_output=True, text=True).stdout.strip()
    assert (obj["sha"], obj["pushed"]) == (head, False)
    for name in ("init", "clone"):
        obj = _obj(case_ws, name)
        assert obj["name"] in ("fresh", "copy")
        assert Path(obj["root"]) == (case_ws.root.parent / obj["name"]).resolve()


def test_doctor_checks(case_ws):
    obj = _obj(case_ws, "doctor")
    names = [c["name"] for c in obj["checks"]]
    assert names[:4] == ["version", "workspace", "requires", "org"]
    assert "backend fake" in names
    assert all(c["detail"] in obj["lines"] or "  " + c["detail"] in obj["lines"] for c in obj["checks"])


CANARY = "sk-ant-canary-0123456789abcdef"


@pytest.mark.parametrize("argv", [["connect", "model", "--json"], ["connect", "model", "anthropic", "--json"],
                                  ["doctor", "--json"]])
def test_secrets_never_in_json(case_ws, argv):
    code, out, err = json_cases.run_json(argv, {**case_ws.env, "ANTHROPIC_API_KEY": CANARY}, case_ws.root)
    assert code in (0, 1), out + err
    json.loads(out)
    assert CANARY not in out and CANARY not in err
    assert CANARY[-8:] not in out + err


def test_docs_lists_a_broken_document_with_a_warning(case_ws):
    for name in ("beta", "gamma"):
        assert json_cases.run_json(["new", name], case_ws.env, case_ws.root)[0] == 0
    (case_ws.docs / "beta" / "heads.yaml").write_text("main: [unclosed\n")
    code, out, err = json_cases.run_json(["docs", "--json"], case_ws.env, case_ws.root)
    assert code == 0, out + err
    obj = json.loads(out)
    jsonschema.validate(obj, schema_of("docs"))
    rows = {r["name"]: r for r in obj["documents"]}
    assert set(rows) == {"alpha", "beta", "gamma"}
    assert rows["alpha"]["main"] == "s001" and rows["gamma"]["main"] == "seed" and "error" not in rows["alpha"]
    assert rows["beta"]["main"] is None and "ParserError" in rows["beta"]["error"]
    assert len(obj["warnings"]) == 1 and obj["warnings"][0].startswith("beta: cannot read its main: ")
    code, out, err = json_cases.run_json(["docs"], case_ws.env, case_ws.root)
    assert code == 0 and len(out.splitlines()) == 3 and "warning: beta: cannot read" in err
