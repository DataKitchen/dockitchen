"""The change stamp (changestamp.py): only a server makes its folder; a command where none ran leaves no trace."""
from dockitchen import changestamp


def test_bump_without_a_server_writes_nothing(tmp_path):
    changestamp.bump(tmp_path)
    assert list(tmp_path.iterdir()) == []
    assert changestamp.signature(tmp_path) is None


def test_ensure_makes_the_folder_and_bump_replaces_the_stamp(tmp_path):
    changestamp.ensure(tmp_path)
    first = changestamp.signature(tmp_path)
    assert first is not None
    assert (tmp_path / changestamp.DIR / ".gitignore").read_text() == "*\n"
    changestamp.bump(tmp_path)
    assert changestamp.signature(tmp_path) != first


def test_ensure_on_a_missing_folder_is_quiet(tmp_path):
    changestamp.ensure(tmp_path / "nope")
    assert not (tmp_path / "nope").exists()
