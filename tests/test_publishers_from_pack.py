"""Publishers come from the org pack (Step 2.2a Task 5): `publishers: {name: path}` in the pack (or the workspace) names
a module file; `get_publisher(name)` loads it by path and returns its attribute `name`. The product ships no
publisher of its own."""
import os
import subprocess
from pathlib import Path

import pytest
import yaml

import dockitchen
from dockitchen import workspace
from dockitchen.publishers import PublishResult, get_publisher

HELLO = '''from dockitchen.publishers import PublishResult

from ._greet import greeting


def hello(doc, settings):
    return PublishResult("hello", {"text": greeting(settings.get("who", "world"))})


def later(doc, settings):
    from .hello import hello as again     # a relative import at call time works too
    return again(doc, settings)
'''


@pytest.fixture(autouse=True)
def _fresh_settings():
    workspace._load.cache_clear()
    yield
    workspace._load.cache_clear()


def _git(cwd, *args) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def acme_pack(tmp_path):
    """A one-publisher Acme pack in a git repo: `publishers: {hello: publishers/hello.py}`. Returns the org: mapping."""
    home = Path(os.environ["HOME"])
    (home / ".gitconfig").write_text("[user]\n\tname = Test Person\n\temail = test@example.com\n"
                                     "[init]\n\tdefaultBranch = main\n")
    repo = tmp_path / "acme-pack"
    (repo / "publishers").mkdir(parents=True)
    (repo / "dockitchen.org.yaml").write_text(yaml.safe_dump(
        {"name": "acme", "publishers": {"hello": "publishers/hello.py", "later": "publishers/hello.py"}}))
    (repo / "publishers" / "hello.py").write_text(HELLO)
    (repo / "publishers" / "_greet.py").write_text('def greeting(who):\n    return f"hello, {who}"\n')
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "pack")
    return {"name": "acme", "repo": str(repo), "rev": _git(repo, "rev-parse", "HEAD")}


def test_publisher_loaded_from_pack_path(tmp_workspace, acme_pack):
    tmp_workspace(org=acme_pack)
    r = get_publisher("hello")(None, {"who": "acme"})
    assert isinstance(r, PublishResult)
    assert r.target == "hello" and r.record == {"text": "hello, acme"}
    assert get_publisher("later")(None, {}).record == {"text": "hello, world"}


def test_workspace_publisher_by_path(tmp_workspace):
    root = tmp_workspace(publishers={"site_note": "pubs/site_note.py"})
    (root / "pubs").mkdir()
    (root / "pubs" / "site_note.py").write_text(
        "from dockitchen.publishers import PublishResult\n\n\n"
        "def site_note(doc, settings):\n    return PublishResult('site_note', {'ok': True})\n")
    assert get_publisher("site_note")(None, {}).record == {"ok": True}


def test_unknown_publisher_lists_known(tmp_workspace, acme_pack):
    tmp_workspace(org=acme_pack)
    with pytest.raises(ValueError, match=r"^unknown publisher: site_draft; the workspace and its org pack define: "
                                         r"hello, later; installed destinations: "):
        get_publisher("site_draft")


def test_unknown_publisher_none_defined(tmp_workspace):
    tmp_workspace()
    with pytest.raises(ValueError, match=r"^unknown publisher: x; the workspace and its org pack define: \(none\); installed destinations: "):
        get_publisher("x")


def test_no_publishers_in_product():
    folder = Path(dockitchen.__file__).resolve().parent / "publishers"
    assert sorted(p.name for p in folder.iterdir() if p.name != "__pycache__") == [
        "__init__.py", "base.py", "command.py", "file.py", "local_site.py", "markdown_html.py", "net.py", "preview.py",
        "service.py", "webhook.py", "website.py", "wordpress.py"]       # the generic destinations only (local_site.py, 0.5.3: the bundled `local-site`,
    # the website destination aimed at the demo site on this computer), preview.py (the app's Publish box previews)
    # net.py (0.7 P0: the checked HTTP every destination that sends over the network uses) and service.py (0.7 P3: the
    # destination base a publisher for a web service builds on) and wordpress.py (0.7 P5: the built-in WordPress publisher)
    import dockitchen.publishers as pubs
    assert not hasattr(pubs, "require_site_repo") and not hasattr(pubs, "published_by_this_doc")
