"""`dockitchen leaks`: the leak gate. Fixtures use made-up words (acmecorp), never a real pattern."""
import subprocess

from dockitchen import leaks
from dockitchen.cli import main as cli_main


def _git(root, *args, env=None):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, env=env)


def _repo(tmp_path, files, author="Jo Doe", message="init"):
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.name", author)
    _git(tmp_path, "config", "user.email", "jo@example.org")
    for name, data in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", message)
    return tmp_path


def _run(capsys, monkeypatch, root, *args, words="acmecorp"):
    if words is None:
        monkeypatch.delenv("DOCKITCHEN_LEAK_WORDS", raising=False)
    else:
        monkeypatch.setenv("DOCKITCHEN_LEAK_WORDS", words)
    code = leaks.main([str(root), *args])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_leaks_needs_words(tmp_path, capsys, monkeypatch):
    _repo(tmp_path, {"a.md": "clean\n"})
    code, out, err = _run(capsys, monkeypatch, tmp_path, words=None)
    assert code == 2
    assert "no leak words: set $DOCKITCHEN_LEAK_WORDS or pass --words-file" in out + err
    assert "0 hits" not in out + err


def test_leaks_finds_word_in_tracked_file(tmp_path, capsys, monkeypatch):
    _repo(tmp_path, {"README.md": "one\ntwo\nBy Acmecorp inc\n"})
    code, out, _ = _run(capsys, monkeypatch, tmp_path)
    assert code == 1
    assert "README.md:3: By Acmecorp inc" in out
    assert "leaks: 1 hits in 1 files" in out


def test_leaks_skips_untracked_and_binary(tmp_path, capsys, monkeypatch):
    _repo(tmp_path, {"a.md": "clean\n", "p.png": b"\x89PNG\0acmecorp"})
    (tmp_path / "new.md").write_text("acmecorp\n")
    code, out, _ = _run(capsys, monkeypatch, tmp_path)
    assert code == 0, out
    assert "leaks: 0 hits in 0 files" in out


def test_leaks_allow_file(tmp_path, capsys, monkeypatch):
    _repo(tmp_path, {".leaks-allow": "Acme/(site|org)\n", "a.md": "see Acme/site\nsee Acme/secret\n"})
    code, out, _ = _run(capsys, monkeypatch, tmp_path, words="acme")
    assert code == 1
    assert "a.md:2:" in out and "a.md:1:" not in out


def test_leaks_history_scans_author_and_message(tmp_path, capsys, monkeypatch):
    _repo(tmp_path, {"a.md": "clean\n"}, author="Jo Acmecorp", message="fix it")
    code, out, _ = _run(capsys, monkeypatch, tmp_path)
    assert code == 0, out
    code, out, _ = _run(capsys, monkeypatch, tmp_path, "--history")
    assert code == 1
    assert "author" in out and "Jo Acmecorp" in out and "(+ 1 commits)" in out


def test_leaks_finds_home_path_with_words(tmp_path, capsys, monkeypatch):
    _repo(tmp_path, {"call.md": "ran /Users/jo.acmecorp/x today\n"})
    code, out, _ = _run(capsys, monkeypatch, tmp_path, words=r"/Users/|acmecorp")
    assert code == 1 and "call.md:1:" in out


def test_leaks_never_prints_pattern(tmp_path, capsys, monkeypatch):
    _repo(tmp_path, {"a.md": "acmecorp|jdoe here\n"}, author="x")
    for args in ([], ["--history"]):
        _, out, err = _run(capsys, monkeypatch, tmp_path, *args, words="acme[c]orp|jdoe")
        assert "acme[c]orp" not in out + err
    _, out, err = _run(capsys, monkeypatch, tmp_path / "nope", words="acme[c]orp")
    assert "acme[c]orp" not in out + err


def test_leaks_words_file_and_bad_root(tmp_path, capsys, monkeypatch):
    _repo(tmp_path, {"a.md": "jdoe\n"})
    wf = tmp_path.parent / "words.txt"
    wf.write_text("nomatch\njdoe\n")
    code, out, _ = _run(capsys, monkeypatch, tmp_path, "--words-file", str(wf), words=None)
    assert code == 1 and "a.md:1:" in out
    code, _, err = _run(capsys, monkeypatch, tmp_path.parent / "nowhere")
    assert code == 2 and "git repository" in err


def test_leaks_is_a_cli_command(tmp_path, capsys, monkeypatch):
    _repo(tmp_path, {"a.md": "clean\n"})
    monkeypatch.setenv("DOCKITCHEN_LEAK_WORDS", "acmecorp")
    assert cli_main(["leaks", str(tmp_path)]) == 0
