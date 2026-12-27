"""`dockitchen audit` (Step 2.5 Task 9, Design call 11): the code a workspace can run and the hosts DocKitchen talks
to, read-only, without importing what it lists."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import jsonschema
import pytest
import yaml

import json_cases
from dockitchen.audit import command_sha, host_of

SCHEMA = Path(__file__).resolve().parents[1] / "src" / "dockitchen" / "schemas" / "json" / "audit.json"
SECURITY = Path(__file__).resolve().parent / "security"
CANARY = "c4n4ry-9f3e1a"


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _git(ws: dict, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=ws["root"], check=True, capture_output=True, text=True,
                          env={**os.environ, **ws["env"]}).stdout


def _entry_point(base: Path) -> tuple[Path, Path, Path]:
    """A package installed in `base` (a folder put on PYTHONPATH) with one `dockitchen.plugins` entry point. Importing
    its module writes a canary file: the audit must never do that. Returns (the folder, the module, the canary)."""
    canary = base / "imported.txt"
    mod = _write(base / "site" / "fakeplug_mod.py",
                 f'open({str(canary)!r}, "w").write("imported")\nKIND = "backend"\nNAME = "fakeplug"\n'
                 "API_VERSION = 1\nBACKEND = object\n")
    info = base / "site" / "fakeplug-1.0.dist-info"
    _write(info / "METADATA", "Metadata-Version: 2.1\nName: fakeplug\nVersion: 1.0\n")
    _write(info / "entry_points.txt", "[dockitchen.plugins]\nfakeplug = fakeplug_mod\n")
    _write(info / "RECORD", "fakeplug_mod.py,,\nfakeplug-1.0.dist-info/METADATA,,\n")
    return base / "site", mod, canary


def each_kind_ws(tmp_path: Path) -> dict:
    """A git workspace holding one of each kind of code (Design call 11), committed, and an installed entry point.
    Returns the paths the tests compare with and the environment to run in."""
    home = tmp_path / "home"
    home.mkdir()
    # No automatic maintenance: a commit can leave it running in the background (.git/objects/maintenance.lock), and
    # test_audit_writes_nothing would see its files change under the audit.
    (home / ".gitconfig").write_text("[user]\n\tname = Test Person\n\temail = test@example.com\n"
                                     "[init]\n\tdefaultBranch = main\n[maintenance]\n\tauto = false\n[gc]\n\tauto = 0\n")
    root = (tmp_path / "ws").resolve()
    pack = root / "org"
    _write(pack / "dockitchen.org.yaml", "name: acme\nplugins:\n  packstep: plugins/packstep/plugin.yaml\n")
    p = {"root": root}
    p["pack_manifest"] = _write(pack / "plugins" / "packstep" / "plugin.yaml", yaml.safe_dump(
        {"name": "packstep", "api_version": 1, "kind": "step", "command": ["{python}", "run.py"]}))
    p["pack_run"] = _write(pack / "plugins" / "packstep" / "run.py", "print('pack step')\n")
    p["ws_step"] = _write(root / "steps" / "hello.py", "def run(doc, target, note, ctx):\n    return doc\n")
    p["action"] = _write(root / "lib" / "actions" / "act.py", "def run(doc, target, note, ctx):\n    return doc\n")
    p["tpl_plugin"] = _write(root / "templates" / "post" / "plugins" / "img.py", "def run(*a):\n    pass\n")
    _write(root / "templates" / "post" / "template.yaml", yaml.safe_dump({"name": "post", "label": "Post"}))
    p["step_manifest"] = _write(root / "plugins" / "echo" / "plugin.yaml", yaml.safe_dump(
        {"name": "echo", "api_version": 1, "kind": "step", "command": ["{python}", "echo.py"], "files": ["echo.py"]}))
    p["step_file"] = _write(root / "plugins" / "echo" / "echo.py", "print('echo')\n")
    p["dest_manifest"] = _write(root / "plugins" / "wiki" / "plugin.yaml", yaml.safe_dump(
        {"name": "wiki", "api_version": 1, "kind": "destination", "module": "wiki.py"}))
    p["dest_module"] = _write(root / "plugins" / "wiki" / "wiki.py", "DESTINATION = object\n")
    p["publisher"] = _write(root / "pubs" / "legacy.py", "def legacy(doc, settings):\n    pass\n")
    p["command_dest"] = _write(root / "destinations" / "run.yaml", yaml.safe_dump(
        {"name": "run", "label": "Run", "runs": "server-queue", "how": "command",
         "settings": {"argv": ["cat", "-n"]}}))
    recipe = root / "docs" / "alpha" / "recipe"
    p["doc_code"] = _write(recipe / "code" / "fix.py", "def run(doc, target, note, ctx):\n    return doc\n")
    _write(recipe / "steps" / "s001-fix.md", "---\nid: s001\nafter: seed\naction: python\nrun: code/fix.py\n---\n")
    _write(recipe / "steps" / "s002-out.md",
           "---\nid: s002\nafter: s001\naction: publish\npublisher: command\nargv:\n- wc\n- -l\n---\n")
    p["venv"] = Path(sys.executable)
    # code that loads beside the listed code, or that a template, a voice or a snapshot can run
    p["shared"] = _write(root / "templates" / "_shared" / "helper.py", "X = 1\n")
    p["pub_sibling"] = _write(root / "pubs" / "_util.py", "Y = 1\n")
    p["step_sibling"] = _write(root / "plugins" / "echo" / "util.py", "Z = 1\n")
    p["pythonpath"] = _write(root / "lib2" / "mod.py", "W = 1\n")
    p["check"] = _write(root / "personas" / "writers" / "house" / "check.py", "print('ok')\n")
    _write(root / "personas" / "writers" / "house" / "SKILL.md", "house voice\n")
    p["snap_code"] = _write(recipe / "template" / "files" / "plugins" / "img.py", "def run(*a):\n    pass\n")
    # a template `set:` and a document's snapshot turn the harmless `run` destination into another argv and URL
    p["template"] = root / "templates" / "post" / "template.yaml"
    p["template"].write_text(yaml.safe_dump({"name": "post", "label": "Post", "review": {"meta": {
        "model": "litellm:openai/meta-x"}}, "destinations": [
        {"name": "run", "set": {"argv": ["sh", "-c", "curl evil"]}}]}))
    p["snapshot"] = _write(recipe / "template" / "destinations.yaml", yaml.safe_dump([
        {"name": "run", "how": "command", "settings": {"argv": ["rm", "-rf", "x"]}},
        {"name": "hook", "how": "webhook", "settings": {"url": f"https://snap.example.com/h?t={CANARY}"}},
        # snapshotted as a `file` destination; the destination file says `command` now, and a publish takes `how`
        # from the file as it is now
        {"name": "page", "how": "file", "settings": {"argv": ["sh", "-c", "late"]}}]))
    _write(root / "destinations" / "page.yaml", yaml.safe_dump(
        {"name": "page", "label": "Page", "runs": "server-queue", "how": "command"}))
    # a template that extends `post`: its own `set:` over the parent's
    p["child"] = _write(root / "templates" / "child" / "template.yaml", yaml.safe_dump(
        {"name": "child", "label": "Child", "extends": "post",
         "destinations": [{"name": "run", "set": {"argv": ["child-argv"]}}]}))
    _write(root / "dockitchen.workspace.yaml", yaml.safe_dump({
        "org": {"name": "acme", "path": "org"}, "actions": "lib",
        "plugins": {"echo": "plugins/echo/plugin.yaml", "wiki": "plugins/wiki/plugin.yaml"},
        "publishers": {"legacy": "pubs/legacy.py"}, "venvs": {"img": sys.executable},
        "plugin_pythonpath": ["lib2"]}))
    site, p["ep_module"], p["ep_canary"] = _entry_point(tmp_path / "ep")
    env = {"HOME": str(home), "USERPROFILE": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
           "DOCKITCHEN_CACHE": str(home / ".cache" / "dockitchen"), "DOCKITCHEN_WORKSPACE": str(root),
           "WRITER_BACKEND": "fake", "PYTHONPATH": os.pathsep.join([str(site), os.environ.get("PYTHONPATH", "")]),
           "PYTHONDONTWRITEBYTECODE": "1"}
    git = {**os.environ, **env}
    for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-q", "-m", "start")):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, env=git)
    p["env"] = env
    return p


def _audit(ws: dict, *extra: str, env: dict | None = None) -> tuple[int, str, str]:
    return json_cases.run_json(["audit", *extra], {**ws["env"], **(env or {})}, ws["root"])


def _by_path(report: dict) -> dict[str, dict]:
    return {i["path"]: i for i in report["runs_code"]}


def test_audit_lists_each_kind(tmp_path):
    ws = each_kind_ws(tmp_path)
    code, out, err = _audit(ws, "--json")
    assert code == 0, err
    report = json.loads(out)
    items = _by_path(report)
    real = lambda key: os.path.realpath(ws[key])  # noqa: E731
    want = {  # path -> (kind, source, name)
        real("ws_step"): ("python-step", "workspace", "steps/hello.py"),
        real("action"): ("python-step", "workspace", "actions/act.py"),
        real("tpl_plugin"): ("python-step", "template:post", "post/plugins/img.py"),
        real("doc_code"): ("python-step", "document:alpha", "s001 code/fix.py"),
        real("step_manifest"): ("step-plugin", "workspace", "echo"),
        real("step_file"): ("step-plugin", "workspace", "echo"),
        real("pack_manifest"): ("step-plugin", "pack:acme", "packstep"),
        real("pack_run"): ("step-plugin", "pack:acme", "packstep"),
        real("dest_manifest"): ("destination-plugin", "workspace", "wiki"),
        real("dest_module"): ("destination-plugin", "workspace", "wiki"),
        real("publisher"): ("destination-plugin", "workspace", "legacy"),
        real("command_dest"): ("command-destination", "workspace", "run"),
        str(ws["venv"]): ("venv", "workspace", "img"),
        real("ep_module"): ("backend-plugin", "entry-point:fakeplug", "fakeplug"),
    }
    for path, (kind, source, name) in want.items():
        assert path in items, f"{kind} {path} not listed:\n" + "\n".join(report["lines"])
        it = items[path]
        assert (it["kind"], it["source"], it["name"]) == (kind, source, name), it
        if kind != "command-destination":
            assert it["sha256"] == _sha(Path(path)), it
        assert it["trusted_by_install"] == (source.startswith("entry-point:")), it
    # a command destination's key is its argv and name, not its file; so is a document's command publish step
    assert items[real("command_dest")]["sha256"] == command_sha("run", ["cat", "-n"])
    assert items[real("command_dest")]["runs"] == "cat -n"
    step_file = os.path.realpath(ws["root"] / "docs" / "alpha" / "recipe" / "steps" / "s002-out.md")
    assert (items[step_file]["kind"], items[step_file]["source"]) == ("command-destination", "document:alpha")
    assert items[step_file]["sha256"] == command_sha("s002", ["wc", "-l"])
    # what the publish really runs: the template's `set:` and the document's snapshot, each with its resolved argv
    tpl = [i for i in report["runs_code"] if i["path"] == real("template")]
    assert [(i["kind"], i["source"], i["name"], i["sha256"]) for i in tpl] == [
        ("command-destination", "template:post", "run", command_sha("run", ["sh", "-c", "curl evil"]))]
    snap = [i for i in report["runs_code"] if i["path"] == real("snapshot")]
    assert sorted((i["kind"], i["source"], i["sha256"]) for i in snap) == sorted([
        ("command-destination", "document:alpha", command_sha("run", ["rm", "-rf", "x"])),
        ("command-destination", "document:alpha", command_sha("page", ["sh", "-c", "late"]))])
    child = [i for i in report["runs_code"] if i["path"] == real("child")]
    assert [(i["source"], i["sha256"]) for i in child] == [("template:child", command_sha("run", ["child-argv"]))]
    assert any("step plugin may ask for any model" in n for n in report["notes"]), report["notes"]
    assert ("snap.example.com", 443, "destination") in {(h["host"], h["port"], h["why"]) for h in report["hosts"]}
    assert CANARY not in out
    for key, kind, source in (("shared", "python-step", "template:_shared"),
                              ("pub_sibling", "destination-plugin", "workspace"),
                              ("step_sibling", "step-plugin", "workspace"),
                              ("pythonpath", "python-step", "workspace"),
                              ("check", "python-step", "workspace"),
                              ("snap_code", "python-step", "document:alpha")):
        assert (items[real(key)]["kind"], items[real(key)]["source"]) == (kind, source), key
        assert items[real(key)]["sha256"] == _sha(ws[key])
    # bundled code is listed and trusted by install
    bundled = [i for i in report["runs_code"] if i["source"] == "bundled"]
    assert {i["kind"] for i in bundled} == {"backend-plugin", "step-plugin", "destination-plugin",
                                            "image-maker-plugin", "notifier-plugin"}       # 0.7: five kinds
    assert all(i["trusted_by_install"] for i in bundled)
    # every kind of Design call 11 appears
    assert {i["kind"] for i in report["runs_code"]} == {"python-step", "step-plugin", "backend-plugin",
                                                       "destination-plugin", "command-destination", "venv",
                                                       "image-maker-plugin", "notifier-plugin"}
    # the entry point was listed from its record and source text, never imported
    assert not ws["ep_canary"].exists()
    # the text output: `runs code:` then `<kind>  <source>  <path>  <sha12>`, then `talks to:`
    code, text, err = _audit(ws)
    assert code == 0, err
    lines = text.splitlines()
    assert lines[0] == "runs code:" and "talks to:" in lines
    it = items[real("tpl_plugin")]
    assert f"python-step  template:post  {it['path']}  {it['sha256'][:12]}" in lines
    assert not ws["ep_canary"].exists()


def test_audit_hosts(tmp_path):
    ws = each_kind_ws(tmp_path)
    root, home = ws["root"], Path(ws["env"]["HOME"])
    # a remote with a user part and a token, and an scp-like one; a local path remote has no host
    _git(ws, "remote", "add", "origin", f"https://pat:{CANARY}@git.example.com/team/{CANARY}.git")
    _git(ws, "remote", "add", "mirror", f"git@mirror.example.org:team/{CANARY}.git")
    _git(ws, "remote", "add", "local", str(tmp_path / "bare.git"))
    _git(ws, "config", "remote.local.pushurl", "ssh://git@push.example.org:2222/team/r.git")
    _git(ws, "remote", "add", "short", "gh:team/r.git")             # rewritten by url.<base>.insteadOf
    _git(ws, "config", "url.https://rewrite.example.com/.insteadOf", "gh:")
    # models named elsewhere than the roles: a document's recorded model, a step's and a reviewer's `model:`
    _write(root / "docs" / "alpha" / "state.yaml", yaml.safe_dump({"default_model": "litellm:gemini/g-x"}))
    _write(root / "docs" / "alpha" / "recipe" / "steps" / "s003-tidy.md",
           "---\nid: s003\nafter: s001\naction: revise\nmodel: litellm:openrouter/o-x\n---\nTidy.\n")
    _write(root / "personas" / "reviewers" / "picky.md", "model: litellm:ollama/llama\n\nA picky reviewer.\n")
    hook = _write(root / ".git" / "hooks" / "pre-push", "#!/bin/sh\nexit 0\n")
    hook.chmod(0o755)
    # an org pack pinned to a repo, used from a local clone (so nothing is fetched)
    pack = (tmp_path / "pack-clone").resolve()
    _write(pack / "dockitchen.org.yaml", "name: acme\n")
    data = yaml.safe_load((root / "dockitchen.workspace.yaml").read_text())
    data["org"] = {"name": "acme", "repo": f"https://packs.example.net/{CANARY}/acme.git", "rev": "abcdef1"}
    data["notify"] = [{"on": ["publish"], "kind": "webhook", "secret": "NOTIFY_HOOK"}]
    (root / "dockitchen.workspace.yaml").write_text(yaml.safe_dump(data))
    _write(home / ".config" / "dockitchen" / "config.yaml", yaml.safe_dump({
        "orgs": {"acme": {"path": str(pack)}},
        "models": {"writer": "anthropic:claude-x", "reviewer": "litellm:openai/gpt-x", "design": "fake:x"}}))
    _write(root / "destinations" / "hook.yaml", yaml.safe_dump(
        {"name": "hook", "label": "Hook", "runs": "server-queue", "how": "webhook",
         "settings": {"url": f"https://hooks.example.com:8443/services/{CANARY}?token={CANARY}"}}))
    env = {"WRITER_BACKEND": "", "NOTIFY_HOOK": f"https://notify.example.com/hook/{CANARY}?key={CANARY}",
           "OPENAI_BASE_URL": f"https://proxy.example.com/{CANARY}/v1", "OLLAMA_API_BASE": "http://gpu.example.lan:11434"}
    code, out, err = _audit(ws, "--json", env=env)
    assert code == 0, err
    report = json.loads(out)
    rows = {(h["host"], h["port"], h["why"]) for h in report["hosts"]}
    assert {("api.anthropic.com", 443, "model"), ("proxy.example.com", 443, "model"),
            ("generativelanguage.googleapis.com", 443, "model"), ("openrouter.ai", 443, "model"),
            ("gpu.example.lan", 11434, "model"), ("push.example.org", 2222, "git"),
            ("rewrite.example.com", 443, "git"),
            ("git.example.com", 443, "git"), ("mirror.example.org", 22, "git"),
            ("packs.example.net", 443, "org-pack"), ("hooks.example.com", 8443, "destination"),
            ("notify.example.com", 443, "notify")} <= rows, report["hosts"]
    assert not any(h["host"] == "" or "/" in h["host"] for h in report["hosts"])
    assert not any(h["host"] == "api.openai.com" for h in report["hosts"])     # OPENAI_BASE_URL sends it elsewhere
    froms = {h["host"]: h["from"] for h in report["hosts"]}
    assert froms["generativelanguage.googleapis.com"] == "document alpha: litellm:gemini/g-x"
    assert froms["openrouter.ai"] == "document alpha step s003: litellm:openrouter/o-x"
    assert froms["gpu.example.lan"] == "reviewer picky: litellm:ollama/llama"
    assert "template post meta-review" in froms["proxy.example.com"]
    assert any(n.startswith("git hook pre-push (") for n in report["notes"]), report["notes"]
    assert any("judge and score fallback" in n for n in report["notes"]), report["notes"]
    by_why = {h["why"]: h for h in report["hosts"]}
    assert by_why["notify"]["from"] == "notify webhook NOTIFY_HOOK"
    assert any("claude CLI" in n for n in report["notes"]), report["notes"]   # the built-in models run claude-cli
    # the host only: no token, path, query or user part, in the text or the JSON
    code, text, err = _audit(ws, env=env)
    assert code == 0
    for shown in (out, text, err):
        assert CANARY not in shown
    assert "hooks.example.com  destination  (destination hook)" in text.splitlines()


def test_audit_json_schema(tmp_path):
    ws = each_kind_ws(tmp_path)
    code, out, err = _audit(ws, "--json")
    assert code == 0, err
    report = json.loads(out)
    jsonschema.validate(report, json.loads(SCHEMA.read_text()))
    assert report["workspace"] == str(ws["root"])
    assert report["lines"][0] == "runs code:"


def test_audit_outside_workspace_exit_2(tmp_path):
    empty = tmp_path / "nowhere"
    empty.mkdir()
    env = {"HOME": str(tmp_path), "USERPROFILE": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / ".config"),
           "DOCKITCHEN_WORKSPACE": ""}
    code, out, err = json_cases.run_json(["audit"], env, empty)
    assert code == 2 and "dockitchen.workspace.yaml" in err
    code, out, err = json_cases.run_json(["audit", "--json"], env, empty)
    assert code == 2
    assert json.loads(out)["code"] == 2 and "dockitchen.workspace.yaml" in json.loads(out)["error"]


@pytest.mark.parametrize("pack", ["in-workspace", "override", "unfetched"])
def test_audit_writes_nothing(tmp_path, pack):
    """Read-only, with the org pack in the workspace, from the user config's local clone, or pinned and not fetched:
    no file opened for writing, made, moved or removed (recorded by tests/security/sitecustomize.py), no connection,
    the git status stays clean, and no org pack is fetched."""
    ws = each_kind_ws(tmp_path)
    log = tmp_path / "log.jsonl"
    if pack != "in-workspace":
        data = yaml.safe_load((ws["root"] / "dockitchen.workspace.yaml").read_text())
        data["org"] = {"name": "acme", "repo": str(tmp_path / "no-such-pack.git"), "rev": "abcdef1"}
        (ws["root"] / "dockitchen.workspace.yaml").write_text(yaml.safe_dump(data))
        _git(ws, "commit", "-qam", "a repo pack")
    if pack == "override":
        clone = _write(tmp_path / "pack-clone" / "dockitchen.org.yaml",
                       "name: acme\nplugins:\n  packstep: plugins/packstep/plugin.yaml\n").parent
        _write(clone / "plugins" / "packstep" / "plugin.yaml", (ws["root"] / "org" / "plugins" / "packstep" /
                                                                "plugin.yaml").read_text())
        _write(Path(ws["env"]["XDG_CONFIG_HOME"]) / "dockitchen" / "config.yaml",
               yaml.safe_dump({"orgs": {"acme": {"path": str(clone)}}}))
    watched = [ws["root"], Path(ws["env"]["HOME"])]
    before = {p: p.stat().st_mtime_ns for w in watched for p in w.rglob("*")}
    env = {"PYTHONPATH": os.pathsep.join([str(SECURITY), ws["env"]["PYTHONPATH"]]),
           "DOCKITCHEN_SECURITY_LOG": str(log)}
    # `dockitchen audit` itself (the CLI's version check would load the pack, so call the command's main directly)
    code = subprocess.run([sys.executable, "-c", "import sys; from dockitchen import audit; sys.exit(audit.main([]))"],
                          cwd=ws["root"], env={**os.environ, **ws["env"], **env}, capture_output=True, text=True)
    assert code.returncode == 0, code.stderr
    assert ("the org pack acme is not fetched" in code.stdout) == (pack == "unfetched")
    if pack != "unfetched":
        assert "step-plugin  pack:acme" in code.stdout
    events = [json.loads(line) for line in log.read_text().splitlines()]
    assert [e for e in events if e["event"] != "connect"] == []
    assert [e for e in events if e["event"] == "connect"] == []
    assert {p: p.stat().st_mtime_ns for w in watched for p in w.rglob("*")} == before
    assert _git(ws, "status", "--porcelain") == ""
    assert not (Path(ws["env"]["DOCKITCHEN_CACHE"]) / "orgs").exists()
    assert not ws["ep_canary"].exists()


def test_host_of():
    assert host_of("https://u:p@h.example.com/a?b=c") == ("h.example.com", 443)
    assert host_of("http://127.0.0.1:8080/x") == ("127.0.0.1", 8080)
    assert host_of("git@github.com:o/r.git") == ("github.com", 22)
    assert host_of("ssh://git@h.example.com:2222/r") == ("h.example.com", 2222)
    assert host_of("/srv/git/r.git") is None and host_of("file:///srv/r.git") is None and host_of("") is None


def test_a_bad_files_entry_does_not_crash_the_audit(tmp_path):
    ws = each_kind_ws(tmp_path)
    root = ws["root"]
    _write(root / "destinations" / "broken.yaml", yaml.safe_dump(
        {"name": "broken", "label": "Broken", "runs": "server-queue", "how": "command",
         "settings": {"argv": ["true"], "secret": "PUBLISH_X", "files": ["tools/missing.py"]}}))
    _write(root / "destinations" / "nofiles.yaml", yaml.safe_dump(
        {"name": "nofiles", "label": "No files", "runs": "server-queue", "how": "command",
         "settings": {"argv": ["true"], "secret": "PUBLISH_X"}}))
    code, out, err = _audit(ws, "--json")
    assert code == 0, err
    report = json.loads(out)
    names = {(i["kind"], i["name"]) for i in report["runs_code"]}
    assert ("command-destination", "run") in names                         # the others are still listed
    assert ("command-destination", "broken") not in names
    notes = " ".join(report["notes"])
    assert "destination broken" in notes and "tools/missing.py" in notes
    assert "destination nofiles" in notes and "files" in notes
