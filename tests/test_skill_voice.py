"""A writer voice may be a layer's skills/<name>/ folder (Agent Skills format), so a generic writing skill is also the
voice. `writers/<name>` resolves to <layer>/personas/writers/<name>/SKILL.md first, then <layer>/skills/<name>/SKILL.md."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from dockitchen import workspace
from dockitchen.engine import store, templates_lib
from dockitchen.engine.personas import load_persona, writer_skill

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "orgpack"


@pytest.fixture(autouse=True)
def _fresh_settings():
    workspace._load.cache_clear()
    yield
    workspace._load.cache_clear()


def _skill(root: Path, name: str, text: str, check: bool = False, personas: bool = True) -> Path:
    """root/skills/<name>/SKILL.md; with `personas`, also the empty root/personas/ a skills/ folder needs to be a voice."""
    if personas:
        (root / "personas").mkdir(exist_ok=True)
    d = root / "skills" / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(text)
    if check:
        (d / "check.py").write_text("print('ok')\n")
    return d


@pytest.fixture
def make_pack(tmp_path):
    def make(files=None):
        home = Path(os.environ["HOME"])
        (home / ".gitconfig").write_text("[user]\n\tname = T\n\temail = t@example.com\n[init]\n\tdefaultBranch = main\n")
        repo = tmp_path / "pack"
        shutil.copytree(FIXTURE, repo)
        for rel, text in (files or {}).items():
            p = repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        g = lambda *a: subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()  # noqa: E731
        g("init", "-q", "-b", "main")
        g("add", "-A")
        g("commit", "-q", "-m", "pack")
        return {"name": "acme", "repo": str(repo), "rev": g("rev-parse", "HEAD")}
    return make


def test_writer_from_pack_skills_folder(tmp_workspace, make_pack):
    org = make_pack({"skills/house/SKILL.md": "pack skill voice\n", "skills/house/check.py": "print('ok')\n"})
    tmp_workspace(org=org)
    p = load_persona("writers/house")
    assert p.text == "pack skill voice\n"
    assert p.check_script is not None and p.check_script.name == "check.py"
    assert p.check_script.parent.name == "house" and p.check_script.parent.parent.name == "skills"


def test_personas_folder_wins_over_skills(tmp_workspace, make_pack):
    org = make_pack({"skills/house/SKILL.md": "from skills\n"})
    root = tmp_workspace(org=org)
    (root / "personas" / "writers" / "house").mkdir(parents=True)
    (root / "personas" / "writers" / "house" / "SKILL.md").write_text("from personas\n")
    _skill(root, "house", "workspace skills\n")
    assert load_persona("writers/house").text == "from personas\n"


def test_workspace_skills_win_over_pack(tmp_workspace, make_pack):
    org = make_pack({"skills/house/SKILL.md": "pack skills\n"})
    root = tmp_workspace(org=org)
    _skill(root, "house", "workspace skills\n", check=True)
    p = load_persona("writers/house")
    assert p.text == "workspace skills\n"
    assert p.check_script is not None and p.check_script.resolve() == (root / "skills" / "house" / "check.py").resolve()


def test_skill_voice_hash_is_text_hash(tmp_workspace):
    root = tmp_workspace()
    _skill(root, "house", "---\nname: house\n---\n# House\n")
    assert load_persona("writers/house").hash == store.sha("---\nname: house\n---\n# House\n")
    assert writer_skill("writers/house") == root / "skills" / "house" / "SKILL.md"


def test_missing_voice_still_missing(tmp_workspace):
    tmp_workspace()
    assert not writer_skill("writers/nope").is_file()
    with pytest.raises(FileNotFoundError):
        load_persona("writers/nope")


def test_template_validate_accepts_skill_voice(tmp_workspace):
    root = tmp_workspace()
    _skill(root, "house", "voice\n")
    errs = templates_lib.validate({"name": "t", "voice": "writers/house", "steps": []})
    assert not [e for e in errs if "voice" in e]
    errs = templates_lib.validate({"name": "t", "voice": "writers/none", "steps": []})
    assert any("voice" in e for e in errs)


def test_voice_choices_list_skill_voice(tmp_workspace, make_pack):
    org = make_pack({"skills/house/SKILL.md": "---\ndescription: Pack voice. More.\n---\n# House Voice\n"})
    root = tmp_workspace(org=org)
    _skill(root, "own", "# Own\n")
    (root / "personas" / "writers" / "own").mkdir(parents=True)
    (root / "personas" / "writers" / "own" / "SKILL.md").write_text("# Own from personas\n")
    got = templates_lib.voice_choices()
    assert got["writers/house"]["label"] == "House Voice"
    assert got["writers/own"]["text"] == "# Own from personas\n"


def test_root_skills_folder_without_personas_is_not_a_voice(tmp_workspace, make_pack):
    """A path pack inside the workspace with no personas/ at the workspace root (DataKitchen's layout): the root's
    skills/ folder is the owner's Claude skills, not voices. Only a skills/ beside a personas/ folder is a voice."""
    root = tmp_workspace()
    pack = root / "org" / "acme"
    (pack / "personas" / "writers" / "house").mkdir(parents=True)
    (pack / "personas" / "writers" / "house" / "SKILL.md").write_text("# House\n")
    (pack / "dockitchen.org.yaml").write_text((FIXTURE / "dockitchen.org.yaml").read_text())
    (root / "dockitchen.workspace.yaml").write_text("org:\n  name: acme\n  path: org/acme\n")
    _skill(root, "slides", "# A Claude skill\n", personas=False)
    _skill(root, "house", "# root skill named like the voice\n", personas=False)
    workspace._load.cache_clear()
    assert not (root / "personas").exists()
    assert sorted(templates_lib.voice_choices()) == ["writers/house"]
    assert writer_skill("writers/house") == pack / "personas" / "writers" / "house" / "SKILL.md"
    assert not writer_skill("writers/slides").is_file()
