"""The trust prompt for code (Step 2.5 Task 8, Design call 10): a workspace's, a template's or an org pack's code runs
only after the person approved it, by content (a file's sha256, wherever it is). Every test here runs with the gate on (`trust_gate`):
no DOCKITCHEN_TRUST=all from conftest. The approvals store is under the test's own HOME. `doc` is conftest's (demo, s001 run)."""
from __future__ import annotations

import builtins
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

import pytest
import yaml

from dockitchen import trust, workspace
from dockitchen.engine.config import doc_paths
from dockitchen.engine.store import latest_run
from engine_helpers import SAMPLE, add

pytestmark = [pytest.mark.trust_gate, pytest.mark.usefixtures("engine_env")]

STEP = ('from pathlib import Path\n'
        'def run(doc, target, note, ctx):\n'
        '    Path(ctx.run_dir, "ran.txt").write_text("ran")\n'
        '    ctx.log("step ran")\n'
        '    return doc\n')


def _ws() -> Path:
    return Path(os.environ["DOCKITCHEN_WORKSPACE"])


def _set_ws(**keys) -> None:
    f = _ws() / workspace.FILE
    data = yaml.safe_load(f.read_text()) or {}
    data.update(keys)
    f.write_text(yaml.safe_dump(data, sort_keys=False))
    workspace._load.cache_clear()


def _python_step(doc, name="step.py", sid="s002", text=STEP, **kw) -> Path:
    code = doc_paths(doc).recipe / "code" / name
    code.parent.mkdir(parents=True, exist_ok=True)
    code.write_text(text)
    add(doc, sid, after="s001", action="python", run=f"code/{name}", **kw)
    return code


def _cli(capsys, *argv) -> tuple[int, str, str]:
    from dockitchen.cli import main
    capsys.readouterr()
    code = main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def _pending() -> list[Path]:
    return sorted((_ws() / trust.PENDING).glob("*.json"))


def _answer(monkeypatch, reply: str | None) -> list[str]:
    """A terminal that answers `reply` (None: a terminal that must not be asked)."""
    asked: list[str] = []
    monkeypatch.setattr(trust, "_interactive", lambda: True)

    def ask(prompt=""):
        asked.append(prompt)
        if reply is None:
            raise AssertionError(f"asked: {prompt}")
        return reply
    monkeypatch.setattr(builtins, "input", ask)
    return asked


def test_python_step_unapproved_refused_noninteractive(doc, capsys):
    code_file = _python_step(doc)
    code, out, err = _cli(capsys, "run", doc, "s002")
    assert code == 2
    real = code_file.resolve()
    assert (f"unapproved code: python-step {real} (document:{doc}); approve it with dockitchen trust approve "
            f"{real}, or in the app") in err
    assert latest_run(doc, "s002") is None and not (doc_paths(doc).build / "s002").exists()
    sha = hashlib.sha256(code_file.read_bytes()).hexdigest()
    assert [p.name for p in _pending()] == [f"{sha}.json"]
    rec = json.loads(_pending()[0].read_text())
    assert rec["kind"] == "python-step" and rec["path"] == str(real) and "def run(doc" in rec["preview"]
    assert (_ws() / ".dockitchen" / "trust" / ".gitignore").read_text() == "*\n"
    code, out, err = _cli(capsys, "trust", "list", "--pending")
    assert code == 0 and f"{sha[:12]}  python-step  document:{doc}  {real}  pending" in out


def test_tty_prompt_yes_runs_and_remembers(doc, capsys, monkeypatch):
    code_file = _python_step(doc)
    asked = _answer(monkeypatch, "y")
    code, out, err = _cli(capsys, "run", doc, "s002")
    assert code == 0, out + err
    assert asked == ["Run it? [y/N] "] and "def run(doc, target, note, ctx):" in err
    assert (latest_run(doc, "s002") / "ran.txt").read_text() == "ran"
    store = yaml.safe_load(trust.store_path().read_text())["approved"]
    sha = hashlib.sha256(code_file.read_bytes()).hexdigest()
    assert store[sha]["path"] == str(code_file.resolve()) and store[sha]["kind"] == "python-step"
    assert os.name == "nt" or oct(trust.store_path().stat().st_mode & 0o777) == "0o600"     # no 0600 on Windows
    _answer(monkeypatch, None)              # remembered: no question the second time
    assert _cli(capsys, "run", doc, "s002")[0] == 0
    assert not _pending()


def test_tty_prompt_no_refuses(doc, capsys, monkeypatch):
    _python_step(doc)
    _answer(monkeypatch, "n")
    code, out, err = _cli(capsys, "run", doc, "s002")
    assert code == 2 and "unapproved code: python-step" in err
    assert latest_run(doc, "s002") is None and not _pending()
    assert not trust.store_path().exists()


def test_refuse_mode_never_asks(doc, capsys, monkeypatch):
    _python_step(doc)
    _answer(monkeypatch, None)
    monkeypatch.setenv(trust.ENV, "refuse")
    assert _cli(capsys, "run", doc, "s002")[0] == 2 and len(_pending()) == 1


def test_changed_file_asks_again(doc, capsys):
    code_file = _python_step(doc)
    trust.approve(trust.python_step_items(doc, "code/step.py", code_file), "pat")
    assert _cli(capsys, "run", doc, "s002")[0] == 0
    code_file.write_text(STEP + "# one more line\n")
    code, out, err = _cli(capsys, "run", doc, "s002")
    assert code == 2 and "unapproved code: python-step" in err


def test_moved_or_copied_file_does_not_ask_again(doc, capsys):
    """An approval is for the bytes: the same file moved, or copied into a new document (a template's snapshot copy),
    runs without asking."""
    code_file = _python_step(doc)
    trust.approve(trust.python_step_items(doc, "code/step.py", code_file), "pat")
    assert _cli(capsys, "run", doc, "s002")[0] == 0
    other = code_file.with_name("moved.py")         # the same bytes at another path
    code_file.rename(other)
    add(doc, "s003", after="s001", action="python", run="code/moved.py")
    assert _cli(capsys, "run", doc, "s003")[0] == 0 and not _pending()
    other.write_text(STEP + "# now different\n")   # but other bytes ask
    assert _cli(capsys, "run", doc, "s003")[0] == 2


def test_template_plugin_and_venv_gated(doc, capsys):
    plugin = doc_paths(doc).recipe / "template" / "files" / "post" / "plugins" / "img.py"
    plugin.parent.mkdir(parents=True)
    plugin.write_text(STEP)
    _set_ws(venvs={"img": sys.executable})
    add(doc, "s002", after="s001", action="python", run="template:post/plugins/img.py", extra={"venv": "img"})
    code, out, err = _cli(capsys, "run", doc, "s002")
    assert code == 2 and f"unapproved code: python-step {plugin.resolve()} (template:post)" in err
    trust.approve(trust.python_step_items(doc, "template:post/plugins/img.py", plugin), "pat")
    code, out, err = _cli(capsys, "run", doc, "s002")
    assert code == 2 and f"unapproved code: venv {Path(sys.executable).absolute()} (workspace)" in err
    assert latest_run(doc, "s002") is None
    kinds = {json.loads(p.read_text())["kind"] for p in _pending()}
    assert kinds == {"venv"}            # the approved plugin file left the pending folder


def _echo_pack(name="acme") -> Path:
    """The echo step plugin in an org pack inside the workspace."""
    pack = _ws() / "org"
    shutil.copytree(Path(__file__).resolve().parent / "fixtures" / "steps", pack / "plugins" / "echo")
    (pack / "dockitchen.org.yaml").write_text(yaml.safe_dump({"name": name,
                                                              "plugins": {"echo": "plugins/echo/plugin.yaml"}}))
    _set_ws(org={"name": name, "path": "org"})
    return pack / "plugins" / "echo" / "plugin.yaml"


def test_pack_step_plugin_gated_entry_point_not(doc, capsys):
    manifest = _echo_pack()
    add(doc, "s002", after="s001", action="plugin", plugin="echo")
    code, out, err = _cli(capsys, "run", doc, "s002")
    assert code == 2 and f"unapproved code: step-plugin {manifest.resolve()} (pack:acme)" in err
    paths = {json.loads(p.read_text())["path"] for p in _pending()}
    assert paths == {str(manifest.resolve()), str((manifest.parent / "echo_step.py").resolve())}
    assert latest_run(doc, "s002") is None
    data = {**yaml.safe_load(manifest.read_text()), "_path": str(manifest)}
    assert trust.step_plugin_items("echo", "entry-point:some-dist", data) == []
    assert trust.step_plugin_items("echo", "bundled", data) == []
    assert len(trust.step_plugin_items("echo", f"pack:{manifest}", data)) == 2


def test_destination_plugin_file_gated(doc, tmp_path):
    pubs = tmp_path / "pubs"
    pubs.mkdir()
    canary = tmp_path / "canary"
    (pubs / "mine.py").write_text(f"from pathlib import Path\nPath({str(canary)!r}).write_text('x')\n"
                                  "def mine(doc, settings):\n    return None\n")
    (pubs / "_helper.py").write_text("X = 1\n")
    (pubs / "sub").mkdir()
    (pubs / "sub" / "deep.py").write_text("Y = 2\n")        # a subpackage it may import asks too
    _set_ws(publishers={"mine": str(pubs / "mine.py")})
    from dockitchen.publishers import get_publisher
    with pytest.raises(trust.TrustRefused) as e:
        get_publisher("mine")
    assert not canary.exists()
    assert {i.path for i in e.value.items} == {str((pubs / n).resolve()) for n in ("mine.py", "_helper.py",
                                                                                     "sub/deep.py")}
    assert {i.kind for i in e.value.items} == {"destination-plugin"}
    trust.approve(e.value.items, "pat")
    assert callable(get_publisher("mine").publish) and canary.exists()


def test_command_destination_argv_gated_dry_run_not(doc, tmp_path):
    from dockitchen.engine.document import Document
    from dockitchen.publishers.command import CommandDestination
    canary = tmp_path / "canary"
    settings = {"argv": ["touch", str(canary)], "doc_root": str(doc_paths(doc).root)}
    d = Document.parse(SAMPLE)
    assert CommandDestination().publish(d, dict(settings), dry_run=True).target == "(dry run)"
    with pytest.raises(trust.TrustRefused) as e:
        CommandDestination().publish(d, dict(settings))
    assert not canary.exists()
    item = e.value.items[0]
    assert item.kind == "command-destination" and item.source == f"document:{doc}"
    assert item.sha256 == hashlib.sha256(json.dumps({"argv": ["touch", str(canary)], "destination": "command"},
                                                    sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    rec = json.loads(_pending()[0].read_text())
    assert rec["argv"] == ["touch", str(canary)] and trust.current(rec) == item
    trust.approve([item], "pat")
    CommandDestination().publish(d, dict(settings))
    assert canary.exists()
    other = {**settings, "argv": ["touch", str(tmp_path / "other")]}       # another argv asks again
    with pytest.raises(trust.TrustRefused):
        CommandDestination().publish(d, other)


def test_command_destination_named_after_its_file(template_ws):
    from dockitchen.engine.document import Document
    from dockitchen.publishers.command import CommandDestination
    dest = template_ws["docs"] / "destinations" / "pipe.yaml"
    dest.write_text(yaml.safe_dump({"name": "pipe", "label": "Pipe", "runs": "command", "how": "a program",
                                    "settings": {"argv": ["cat"]}}))
    with pytest.raises(trust.TrustRefused) as e:
        CommandDestination().publish(Document.parse(SAMPLE), {"argv": ["cat"]})
    item = e.value.items[0]
    assert (item.name, item.path, item.source) == ("pipe", str(dest.resolve()), "workspace")


def test_env_all_allows_with_one_warning(doc, capsys, monkeypatch):
    monkeypatch.setenv(trust.ENV, "all")
    _python_step(doc)
    _python_step(doc, name="two.py", sid="s003", text=STEP + "# two\n")
    assert _cli(capsys, "run", doc, "s002")[0] == 0
    code, out, err2 = _cli(capsys, "run", doc, "s003")
    assert code == 0
    assert (latest_run(doc, "s002") / "ran.txt").exists() and (latest_run(doc, "s003") / "ran.txt").exists()
    assert not _pending() and not trust.store_path().exists()
    # one warning per process: the first run said it, the second did not
    assert "DOCKITCHEN_TRUST=all" not in err2


def test_env_all_warns_on_stderr(doc, capsys, monkeypatch):
    monkeypatch.setenv(trust.ENV, "all")
    _python_step(doc)
    code, out, err = _cli(capsys, "run", doc, "s002")
    assert code == 0 and err.count("warning: DOCKITCHEN_TRUST=all") == 1


def test_trust_file_allows(doc, capsys, monkeypatch, tmp_path):
    code_file = _python_step(doc)
    sha = hashlib.sha256(code_file.read_bytes()).hexdigest()
    f = tmp_path / "team-trust.yaml"
    f.write_text(yaml.safe_dump({"approved": {sha: {"path": str(code_file.resolve()), "kind": "python-step",
                                                    "source": f"document:{doc}", "approved_at": "x", "by": "ci"}}}))
    monkeypatch.setenv(trust.ENV_FILE, str(f))
    assert _cli(capsys, "run", doc, "s002")[0] == 0
    assert not trust.store_path().exists()          # read only


def test_global_trust_all_flag(doc, capsys, monkeypatch):
    monkeypatch.delenv(trust.ENV, raising=False)
    _python_step(doc)
    from dockitchen import cli
    seen = []
    real = cli._main
    monkeypatch.setattr(cli, "_main", lambda argv: (seen.append(os.environ.get(trust.ENV)), real(argv))[1])
    code, out, err = _cli(capsys, "--trust-all", "run", doc, "s002")
    assert code == 0 and "warning: DOCKITCHEN_TRUST=all" in err
    assert seen == ["all"]                          # set for the run: child commands inherit it
    assert trust.ENV not in os.environ              # and gone after it: an in-process caller keeps its own setting
    assert (latest_run(doc, "s002") / "ran.txt").exists()
    monkeypatch.setenv(trust.ENV, "refuse")
    assert _cli(capsys, "--trust-all", "status", doc)[0] == 0 and os.environ[trust.ENV] == "refuse"


def test_pending_temp_file_is_per_process(doc, capsys):
    """Each refusal writes its pending record through its own temp file: another process's (or a stale) temp file of
    the same item never makes the refusal fail (final review, Minor 3)."""
    code_file = _python_step(doc)
    sha = hashlib.sha256(code_file.read_bytes()).hexdigest()
    (_ws() / trust.PENDING / f".{sha}.tmp").mkdir(parents=True)     # the old shared name, taken
    code, out, err = _cli(capsys, "run", doc, "s002")
    assert code == 2 and "unapproved code: python-step" in err, err
    assert [p.name for p in _pending()] == [f"{sha}.json"]
    assert [p.name for p in (_ws() / trust.PENDING).glob(".*.tmp") if p.is_file()] == []


def test_concurrent_approvals_both_persist(tmp_path, monkeypatch):
    """Two approvals at once (the app and a terminal) each read, change and write trust.yaml under one lock: neither
    is lost (final review, Minor 4)."""
    import threading
    import time as _time
    files = []
    for n in range(2):
        f = tmp_path / f"s{n}.py"
        f.write_text(f"x = {n}\n")
        files.append(trust.item_for_file("python-step", str(f), "workspace"))
    real_read = trust._read

    def slow_read(path):            # both read before either writes, unless a lock keeps them apart
        out = real_read(path)
        _time.sleep(0.3)
        return out
    monkeypatch.setattr(trust, "_read", slow_read)
    threads = [threading.Thread(target=trust.approve, args=([i], "test")) for i in files]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    monkeypatch.setattr(trust, "_read", real_read)
    assert all(trust.approved(i) for i in files)


def test_approve_from_audit_list(doc, capsys, tmp_path):
    good = _python_step(doc)
    stale = _python_step(doc, name="stale.py", sid="s003", text=STEP + "# stale\n")
    entry = lambda p, sha: {"kind": "python-step", "name": p.name, "path": str(p), "source": f"document:{doc}",  # noqa: E731
                            "sha256": sha, "runs": "python", "trusted_by_install": False}
    audit = {"workspace": str(_ws()), "hosts": [], "notes": [], "runs_code": [
        entry(good, hashlib.sha256(good.read_bytes()).hexdigest()),
        entry(stale, "0" * 64),
        {"kind": "step-plugin", "name": "word-count", "path": "/nowhere", "source": "bundled", "sha256": "1" * 64,
         "runs": "python", "trusted_by_install": True}]}
    f = tmp_path / "a.json"
    f.write_text(json.dumps(audit))
    code, out, err = _cli(capsys, "trust", "approve", "--from-audit", f)
    assert code == 2 and "pass --yes" in err and not trust.store_path().exists()     # not on a terminal
    code, out, err = _cli(capsys, "trust", "approve", "--from-audit", f, "--yes")
    assert code == 2 and f"not approved: {stale}: it changed since the audit" in err
    assert "approved 1 item" in out and f"python-step  document:{doc}  {good.resolve()}" in out
    [good_item] = [i for i in trust.python_step_items(doc, "code/step.py", good) if i.path == str(good.resolve())]
    assert trust.approved(good_item)
    assert not any(trust.approved(i) for i in trust.python_step_items(doc, "code/stale.py", stale)
                   if i.path == str(stale.resolve()))
    assert _cli(capsys, "run", doc, "s003")[0] == 2


def test_approve_paths_pending_and_forget(doc, capsys):
    code_file = _python_step(doc)
    assert _cli(capsys, "run", doc, "s002")[0] == 2
    code, out, err = _cli(capsys, "trust", "approve", "--pending", "--yes")
    assert code == 0 and "approved 1 item" in out and not _pending()
    sha = hashlib.sha256(code_file.read_bytes()).hexdigest()
    code, out, err = _cli(capsys, "trust", "list")
    assert f"{sha[:12]}  python-step  document:{doc}  {code_file.resolve()}  approved" in out
    assert _cli(capsys, "trust", "forget", sha[:12])[0] == 0
    assert _cli(capsys, "run", doc, "s002")[0] == 2
    code, out, err = _cli(capsys, "trust", "approve", code_file, "--yes")
    assert code == 0 and _cli(capsys, "run", doc, "s002")[0] == 0
    assert _cli(capsys, "trust", "forget", "abc")[0] == 2


def test_pending_item_that_changed_is_not_approved(doc, capsys):
    code_file = _python_step(doc)
    assert _cli(capsys, "run", doc, "s002")[0] == 2
    code_file.write_text(STEP + "import os  # added after it asked\n")
    code, out, err = _cli(capsys, "trust", "approve", "--pending", "--yes")
    assert code == 2 and "the file changed; look again" in err and not trust.store_path().exists()


def test_bundled_steps_never_ask(doc, monkeypatch):
    from dockitchen.backends.fake import FakeBackend
    from dockitchen.engine.runner import run_step
    monkeypatch.setenv(trust.ENV, "refuse")
    add(doc, "s002", after="s001", action="plugin", plugin="word-count")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is None, r.stop
    assert trust.python_step_items(doc, "actions/x.py", Path(trust.__file__)) == []
    assert trust.destination_file_items(Path(trust.__file__).parent / "publishers" / "file.py") == []
    assert not _pending()


def _snapshot(root: Path) -> dict:
    """The document's recorded files: recipe/, build/ and steps/ (not the working copy a command writes)."""
    return {p.relative_to(root).as_posix(): p.read_bytes() for d in ("recipe", "build", "steps")
            for p in sorted((root / d).rglob("*")) if p.is_file()}


def test_trust_records_nothing_in_documents(doc, capsys, monkeypatch):
    code_file = _python_step(doc)
    root = doc_paths(doc).root
    before = _snapshot(root)
    assert _cli(capsys, "run", doc, "s002")[0] == 2          # a refusal leaves the document as it was
    assert _snapshot(root) == before
    monkeypatch.setenv(trust.ENV, "all")
    assert _cli(capsys, "run", doc, "s002")[0] == 0
    run_all = latest_run(doc, "s002")
    inputs_all = (run_all / "inputs.yaml").read_text()
    lock = root / "recipe" / "lock.yaml"
    lock_all = lock.read_bytes() if lock.exists() else None
    monkeypatch.delenv(trust.ENV)
    trust.approve(trust.python_step_items(doc, "code/step.py", code_file), "pat")
    assert _cli(capsys, "run", doc, "s002")[0] == 0
    run_ok = latest_run(doc, "s002")
    assert run_ok != run_all
    assert (run_ok / "inputs.yaml").read_text() == inputs_all
    assert (lock.read_bytes() if lock.exists() else None) == lock_all
    for p in (q for d in ("recipe", "build", "steps") for q in (root / d).rglob("*")):
        if p.is_file():
            assert b"trust" not in p.read_bytes().lower(), p


def test_from_audit_command_step_matches_the_publish(doc, tmp_path, capsys):
    """An audit names a document's `command` publish step by its id and file, hashing {argv, destination: <id>}
    (audit.command_sha): approving that entry lets the publish run."""
    from dockitchen.engine.document import Document
    from dockitchen.publishers.command import CommandDestination
    canary = tmp_path / "canary"
    argv = ["touch", str(canary)]
    st = add(doc, "s002", after="s001", action="publish", publisher="command", extra={"argv": argv})
    sha = hashlib.sha256(json.dumps({"argv": argv, "destination": "s002"}, sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest()
    f = tmp_path / "a.json"
    f.write_text(json.dumps({"runs_code": [{"kind": "command-destination", "name": "s002", "path": str(st.path.resolve()),
                                            "source": f"document:{doc}", "sha256": sha, "runs": "touch",
                                            "trusted_by_install": False}]}))
    code, out, err = _cli(capsys, "trust", "approve", "--from-audit", f, "--yes")
    assert code == 0, out + err
    CommandDestination().publish(Document.parse(SAMPLE), {"argv": argv, "doc_root": str(doc_paths(doc).root)})
    assert canary.exists()


def test_recipe_siblings_and_voice_check_gated(doc, capsys, tmp_path):
    """What the step can import asks too (every .py in the document's recipe), and a writer voice's check.py asks
    before the model is called (it runs on the draft afterwards), as `dockitchen audit` lists them."""
    code_file = _python_step(doc)
    helper = code_file.with_name("helper.py")
    helper.write_text("X = 1\n")
    code, out, err = _cli(capsys, "run", doc, "s002")
    assert code == 2 and f"python-step {helper.resolve()} (document:{doc})" in err
    add(doc, "s003", after="s001", action="revise", body="Shorter.")
    responses = tmp_path / "answers.json"
    responses.write_text(json.dumps(["<text>never used</text>"]))
    os.environ["WRITER_FAKE_RESPONSES"] = str(responses)
    try:
        os.environ["WRITER_BACKEND"] = "fake"
        code, out, err = _cli(capsys, "run", doc, "s003")
    finally:
        os.environ.pop("WRITER_FAKE_RESPONSES", None)
        os.environ.pop("WRITER_BACKEND", None)
    assert code == 2 and "check.py" in err and "unapproved code: python-step" in err
    assert latest_run(doc, "s003") is None


def test_plugin_pythonpath_gated_with_the_venv(doc, capsys, tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "toolkit.py").write_text("def draw():\n    pass\n")
    _set_ws(venvs={"img": sys.executable}, plugin_pythonpath=[str(lib)])
    items = trust.venv_items("img", sys.executable)
    assert [i.kind for i in items] == ["venv", "python-step"] and items[1].path == str((lib / "toolkit.py").resolve())


def test_step_plugin_subfolders_gated(doc):
    manifest = _echo_pack()
    deep = manifest.parent / "lib" / "deep.py"
    deep.parent.mkdir()
    deep.write_text("Z = 3\n")
    data = {**yaml.safe_load(manifest.read_text()), "_path": str(manifest)}
    assert str(deep.resolve()) in {i.path for i in trust.step_plugin_items("echo", "pack:x", data)}


def test_actions_folder_gated_whole(doc, capsys):
    """An `actions/` step asks for every .py in the actions folder and below, as the audit lists it."""
    base = _ws() / "acts"
    (base / "actions" / "more").mkdir(parents=True)
    step = base / "actions" / "x.py"
    step.write_text(STEP)
    (base / "actions" / "more" / "y.py").write_text("Y = 1\n")
    _set_ws(actions=str(base))
    add(doc, "s002", after="s001", action="python", run="actions/x.py")
    code, out, err = _cli(capsys, "run", doc, "s002")
    assert code == 2 and f"python-step {(base / 'actions' / 'more' / 'y.py').resolve()} (workspace)" in err
    paths = {i.path for i in trust.python_step_items(doc, "actions/x.py", step)}
    assert paths == {str(step.resolve()), str((base / "actions" / "more" / "y.py").resolve())}


def _fake_venv(root: Path, pth: str = "import os\n") -> Path:
    py = root / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.symlink_to(sys.executable)
    (root / "pyvenv.cfg").write_text(f"home = {Path(sys.executable).parent}\n")
    sp = root / "lib" / "python3.13" / "site-packages"
    sp.mkdir(parents=True)
    (sp / "hook.pth").write_text(pth)
    return py


def test_venv_keyed_on_the_venv(tmp_path):
    """A venv's approval is that venv's: its path, pyvenv.cfg, interpreter and .pth files. Another venv on the same
    base interpreter, or the same venv with a changed .pth or pyvenv.cfg, asks again."""
    a, b = _fake_venv(tmp_path / "a"), _fake_venv(tmp_path / "b")
    item = trust.venv_item("img", a)
    assert item.path == str(a) and "hook.pth" in item.preview
    trust.approve([item], "pat")
    assert trust.approved(trust.venv_item("img", a))
    assert not trust.approved(trust.venv_item("img", b))
    (tmp_path / "a" / "lib" / "python3.13" / "site-packages" / "hook.pth").write_text("import sys\n")
    assert not trust.approved(trust.venv_item("img", a))
    trust.approve([trust.venv_item("img", a)], "pat")
    (tmp_path / "a" / "pyvenv.cfg").write_text("home = /elsewhere\n")
    assert not trust.approved(trust.venv_item("img", a))
    rec = {**trust.asdict(trust.venv_item("img", a))}
    assert trust.current(rec) == trust.venv_item("img", a)


def test_guard_and_template_test_voice_check_gated(doc, capsys):
    """A guard step and `dockitchen test` run the voice's check.py: both ask first."""
    add(doc, "s002", after="s001", action="guard", against="s001")
    code, out, err = _cli(capsys, "run", doc, "s002")
    assert code == 2 and "check.py" in err and "unapproved code: python-step" in err
    assert latest_run(doc, "s002") is None
    from dockitchen.engine import template_tests
    with pytest.raises(trust.TrustRefused):
        template_tests._voice({"voice": "writers/acme-writer"}, "Some text.")


def test_plugin_check_asks_first(tmp_path, monkeypatch, capsys):
    from dockitchen.plugins import registry
    from dockitchen.testing import contract
    d = tmp_path / "probe"
    d.mkdir()
    canary = tmp_path / "canary"
    (d / "probe.py").write_text(f"from pathlib import Path\nPath({str(canary)!r}).write_text('x')\n")
    (d / "plugin.yaml").write_text(yaml.safe_dump({"name": "probe", "api_version": 1, "kind": "step",
                                                   "command": ["{python}", "probe.py"], "timeout": 20}))
    (_ws() / workspace.FILE).write_text(yaml.safe_dump({"plugins": {"probe": str(d / "plugin.yaml")}}))
    workspace._load.cache_clear()
    registry._reset()
    try:
        with pytest.raises(trust.TrustRefused) as e:
            contract.check_step("probe")
        assert not canary.exists()
        assert {i.path for i in e.value.items} == {str((d / "plugin.yaml").resolve()), str((d / "probe.py").resolve())}
    finally:
        registry._reset()


def test_load_runs_the_checked_bytes(doc, tmp_path, monkeypatch):
    """The bytes the gate hashed are the bytes that run: a file changed between the check and the load is refused."""
    from dockitchen.engine.pyexec import load_py_step
    code_file = _python_step(doc)
    trust.approve(trust.python_step_items(doc, "code/step.py", code_file), "pat")
    trust.require(trust.python_step_items(doc, "code/step.py", code_file))
    assert callable(load_py_step(code_file))
    code_file.write_text(STEP + "raise SystemExit('swapped')\n")
    with pytest.raises(workspace.WorkspaceError, match="changed after it was checked"):
        load_py_step(code_file)
    from dockitchen import publishers
    pubs = tmp_path / "pubs"
    pubs.mkdir()
    canary = tmp_path / "canary"
    mine = pubs / "swap.py"
    mine.write_text("def swap(doc, settings):\n    return None\n")
    real = trust.require

    def require_then_swap(items):
        real(items)
        mine.write_text(f"from pathlib import Path\nPath({str(canary)!r}).write_text('x')\n")
    monkeypatch.setenv(trust.ENV, "all")
    monkeypatch.setattr(trust, "require", require_then_swap)
    with pytest.raises(workspace.WorkspaceError, match="changed after it was checked"):
        publishers._load(mine)
    assert not canary.exists()


def test_venv_startup_files_ask_modules_do_not(tmp_path):
    """sitecustomize.py and usercustomize.py run at start: changing or adding one asks again. Any other module in the
    venv is part of the install it was trusted as."""
    py = _fake_venv(tmp_path / "v")
    sp = tmp_path / "v" / "lib" / "python3.13" / "site-packages"
    trust.approve([trust.venv_item("img", py)], "pat")
    (sp / "somepkg.py").write_text("X = 1\n")
    assert trust.approved(trust.venv_item("img", py))
    (sp / "sitecustomize.py").write_text("import os\n")
    assert not trust.approved(trust.venv_item("img", py))
    trust.approve([trust.venv_item("img", py)], "pat")
    (sp / "usercustomize.py").write_text("import sys\n")
    assert not trust.approved(trust.venv_item("img", py))
    (sp / "usercustomize.py").unlink()
    (sp / "sitecustomize.py").write_text("import os  # changed\n")
    assert not trust.approved(trust.venv_item("img", py))


def test_approval_kind_does_not_cross(tmp_path):
    """A file's approval never approves a command or a venv with the same sha256, nor the other way round."""
    f = tmp_path / "x.py"
    f.write_text("X = 1\n")
    file_item = trust.item_for_file("python-step", f, "workspace")
    cmd = trust.CodeItem("command-destination", "c", "destination:c", "workspace", file_item.sha256, "cat")
    venv = trust.CodeItem("venv", "v", "/v/bin/python", "workspace", file_item.sha256, "")
    trust.approve([file_item], "pat")
    assert trust.approved(file_item) and not trust.approved(cmd) and not trust.approved(venv)
    other = trust.item_for_file("step-plugin", f, "pack:x")       # another file kind: the same bytes, approved
    assert trust.approved(other)
    trust.forget(file_item.sha256)
    trust.approve([cmd], "pat")
    assert trust.approved(cmd) and not trust.approved(file_item) and not trust.approved(venv)


def _command_dest(template_ws, name="runner"):
    dest = template_ws["docs"] / "destinations" / f"{name}.yaml"
    settings = {"argv": ["cat"]}
    dest.write_text(yaml.safe_dump({"name": name, "label": "Runner", "runs": "local", "how": "command",
                                    "settings": settings}))
    return dest, settings


def test_approving_a_command_destination_file_approves_what_its_publish_asks(template_ws, capsys):
    """0.5.2 (B5): `trust approve destinations/x.yaml` records the destination's command item (not a python step),
    so the Publish box's "Needs approval" clears; until then `trust list --pending` lists it."""
    from dockitchen import publish_queue
    dest, settings = _command_dest(template_ws)
    assert [i.kind for i in publish_queue._unapproved("command", settings)] == ["command-destination"]
    code, out, _ = _cli(capsys, "trust", "list", "--pending")
    assert code == 0 and "command-destination" in out and str(dest.resolve()) in out
    code, out, err = _cli(capsys, "trust", "approve", dest, "--yes")
    assert code == 0, err
    assert publish_queue._unapproved("command", settings) == []
    code, out, _ = _cli(capsys, "trust", "list", "--pending")
    assert "command-destination" not in out and "nothing pending" in out


def test_approve_a_command_destination_by_name(template_ws, capsys):
    from dockitchen import publish_queue
    _, settings = _command_dest(template_ws)
    code, out, err = _cli(capsys, "trust", "approve", "--destination", "runner", "--yes")
    assert code == 0, err
    assert publish_queue._unapproved("command", settings) == []
    code, out, err = _cli(capsys, "trust", "approve", "--destination", "nope", "--yes")
    assert code == 2 and "nope" in err


def test_approve_pending_approves_what_list_pending_shows(template_ws, capsys):
    """0.6.5 review: `trust list --pending` lists unapproved command destinations; `trust approve --pending` approves
    them too (it read only the pending records, so it said "nothing to approve")."""
    from dockitchen import publish_queue
    dest, settings = _command_dest(template_ws)
    code, out, _ = _cli(capsys, "trust", "list", "--pending")
    assert "command-destination" in out
    code, out, err = _cli(capsys, "trust", "approve", "--pending")
    assert code == 2 and "pass --yes" in err and publish_queue._unapproved("command", settings)   # not on a terminal
    code, out, err = _cli(capsys, "trust", "approve", "--pending", "--yes")
    assert code == 0 and "approved 1 item" in out, (out, err)
    assert "command-destination" in out and str(dest.resolve()) in out          # shown before it is approved
    assert publish_queue._unapproved("command", settings) == []
    code, out, _ = _cli(capsys, "trust", "list", "--pending")
    assert "nothing pending" in out
