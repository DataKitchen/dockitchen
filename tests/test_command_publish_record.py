"""0.5.2 (B6): a `command` destination's publish is recorded in published.json (keyed by the destination), with the
url the command reports (a last line that is an https URL, or `DOCKITCHEN_RESULT {...}`), else the destination's
`page_url`; the job line shows it, never "None". It locks the document against deletes only with `website: true`."""
from __future__ import annotations

import json
import sys

import pytest
import yaml

import json_cases as jc
from dockitchen import portable
from dockitchen.engine.cli import _publish_line, locks_delete
from dockitchen.publishers.command import command_result

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="sh-free, but the fixture's paths are POSIX")


def setup(tmp_path, out: str, **fields):
    f = jc.build(tmp_path / "w")
    argv = [sys.executable, "-c", f"import sys; sys.stdin.read(); print({out!r})"]
    (f.root / "org" / "destinations" / "cal.yaml").write_text(yaml.safe_dump(
        {"name": "cal", "label": "Calendar", "runs": "local", "how": "command", "settings": {"argv": argv},
         **fields}))
    return f, {**f.env, "DOCKITCHEN_TRUST": "all"}


def publish(f, env):
    code, out, err = jc.run_json(["publish", jc.DOC, "--to", "cal", "--json"], env, f.root)
    obj = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
    return code, obj, out + err


def published(f) -> dict:
    p = f.docs / jc.DOC / "published.json"
    return json.loads(p.read_text()) if p.is_file() else {}


def test_a_command_that_prints_a_url_is_recorded_published(tmp_path, monkeypatch):
    f, env = setup(tmp_path, "scheduled\nhttps://cal.example.com/post/42")
    code, obj, text = publish(f, env)
    assert code == 0, text
    rec = published(f)["cal"]
    assert rec["url"] == "https://cal.example.com/post/42" and rec["kind"] == "command" and rec["step"]
    assert "website" not in rec
    assert obj["record"]["url"] == "https://cal.example.com/post/42"
    from dockitchen.app.api import publish as box
    from dockitchen import workspace
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(f.root)
    workspace._load.cache_clear()
    row = next(r for r in box._history(jc.DOC) if r["target"] == "cal")
    assert row["url"] == "https://cal.example.com/post/42" and row["pending"] is False
    # not a website publish: the document can still be deleted
    code, out, err = jc.run_json(["delete", jc.DOC], env, f.root)
    assert code == 0, out + err


def test_a_result_line_is_parsed_and_page_url_is_the_fallback(tmp_path):
    f, env = setup(tmp_path, 'DOCKITCHEN_RESULT {"url": "https://x.example.com/a", "path": "posts/a.md"}')
    code, obj, text = publish(f, env)
    assert code == 0, text
    rec = published(f)["cal"]
    assert rec["url"] == "https://x.example.com/a" and rec["path"] == "posts/a.md"


def test_page_url_is_used_when_the_command_says_nothing(tmp_path):
    f = jc.build(tmp_path / "w")
    argv = [sys.executable, "-c", "import sys; sys.stdin.read(); print('ok')"]
    (f.root / "org" / "destinations" / "cal.yaml").write_text(yaml.safe_dump(
        {"name": "cal", "label": "Calendar", "runs": "local", "how": "command",
         "settings": {"argv": argv, "page_url": "https://cal.example.com/{slug}/"}}))
    code, obj, text = publish(f, {**f.env, "DOCKITCHEN_TRUST": "all"})
    assert code == 0, text
    assert published(f)["cal"]["url"].startswith("https://cal.example.com/")


def test_with_nothing_reported_the_line_says_published_not_none(tmp_path):
    f, env = setup(tmp_path, "ok")
    code, obj, text = publish(f, env)
    assert code == 0, text
    rec = published(f)["cal"]
    assert "url" not in rec and rec["kind"] == "command"
    assert _publish_line({"status": "done", "doc": "d", "target": "cal", "path": None}) == "done d -> cal: published"
    assert _publish_line({"status": "done", "doc": "d", "target": "cal", "url": "https://e.com/x"}) == \
        "done d -> cal: https://e.com/x"
    assert "None" not in text


def test_website_true_locks_the_document(tmp_path):
    f, env = setup(tmp_path, "https://cal.example.com/1", website=True)
    code, obj, text = publish(f, env)
    assert code == 0, text
    assert published(f)["cal"]["website"] is True
    code, out, err = jc.run_json(["delete", jc.DOC], env, f.root)
    assert code == 2 and "published to a website" in out + err


@pytest.mark.parametrize("stdout, want", [
    ("https://a.example.com/x", {"url": "https://a.example.com/x"}),
    ("noise\nhttps://a.example.com/x\n\n", {"url": "https://a.example.com/x"}),
    ("http://a.example.com/x", {}),
    ("see https://a.example.com/x", {}),
    ("https://a.example.com/x\nthen more", {}),
    ('DOCKITCHEN_RESULT {"url": "https://a.example.com/y"}\nbye', {"url": "https://a.example.com/y"}),
    ('DOCKITCHEN_RESULT {"path": "p/a.md"}', {"path": "p/a.md"}),
    ('DOCKITCHEN_RESULT {"url": "http://a.example.com/y"}', {}),
    ('DOCKITCHEN_RESULT {"url": "https://a.example.com/y", "token": "x"}', {}),
    ("DOCKITCHEN_RESULT not json", {}),
    ("DOCKITCHEN_RESULT [1]", {}),
    ("", {}),
])
def test_command_result(stdout, want):
    assert command_result(stdout) == want


def test_locks_delete():
    assert locks_delete("dk-blog:main", {"path": "x"}) is True
    assert locks_delete("gdoc", {}) is False
    assert locks_delete("cal", {"kind": "command"}) is False
    assert locks_delete("cal@short", {"kind": "command", "website": True}) is True


def test_command_destination_cannot_overwrite_website_entry(tmp_path):
    """A command destination named like an existing website publish is refused before the command runs."""
    f = jc.build(tmp_path / "w")
    marker = tmp_path / "ran"
    argv = [sys.executable, "-c", f"import sys, pathlib; sys.stdin.read(); pathlib.Path({str(marker)!r}).write_text('x')"]
    (f.root / "org" / "destinations" / "website.yaml").write_text(yaml.safe_dump(
        {"name": "website", "label": "Site", "runs": "local", "how": "command", "settings": {"argv": argv}}))
    entry = {"path": "posts/a.md", "slug": "a", "step": "s1"}
    (f.docs / jc.DOC / "published.json").write_text(json.dumps({"website": entry}))
    code, out, err = jc.run_json(["publish", jc.DOC, "--to", "website", "--json"],
                                 {**f.env, "DOCKITCHEN_TRUST": "all"}, f.root)
    assert code != 0, out + err         # the step exits 2 (BadInput); `publish --to` reports the failed step as 1
    assert "has the same name as a website publish of this document; rename the destination" in out + err
    assert not marker.exists()
    assert json.loads((f.docs / jc.DOC / "published.json").read_text()) == {"website": entry}
