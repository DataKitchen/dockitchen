"""`dockitchen leaks`: the leak gate. Fixtures use made-up words (acmecorp), never a real pattern."""
import subprocess
import sys

import pytest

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
    assert "README.md:3: Acmecorp" in out
    assert "leaks: 1 hits in 1 files" in out


def test_leaks_skips_untracked_and_binary(tmp_path, capsys, monkeypatch):
    _repo(tmp_path, {"a.md": "clean\n", "p.png": b"\x89PNG\0acmecorp"})
    (tmp_path / "new.md").write_text("acmecorp\n")
    code, out, _ = _run(capsys, monkeypatch, tmp_path)
    assert code == 0, out
    assert "leaks: 0 hits in 0 files (scanned 1 files)" in out


def test_leaks_summary_counts_what_was_scanned(tmp_path, capsys, monkeypatch):
    _repo(tmp_path, {"a.md": "clean\n", "b.md": "clean\n", "sub/c.txt": "x\n", "p.png": b"\x89PNG\0"})
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "two")
    code, out, _ = _run(capsys, monkeypatch, tmp_path)
    assert code == 0 and out.strip().splitlines()[-1] == "leaks: 0 hits in 0 files (scanned 3 files)"
    code, out, _ = _run(capsys, monkeypatch, tmp_path, "--history")
    assert code == 0 and out.strip().splitlines()[-1] == "leaks: 0 hits in 0 files (+ 0 commits) (scanned 3 files, 2 commits)"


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
    assert "author" in out and "Acmecorp" in out and "(+ 1 commits)" in out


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


# ---- fix round 1
def test_leaks_bad_encoding_files_exit_2(tmp_path, capsys, monkeypatch):
    _repo(tmp_path, {"a.md": "x\n"})
    bad = tmp_path.parent / "bad.txt"
    bad.write_bytes(b"\xff\xfe\x00acme\n")
    code, _, err = _run(capsys, monkeypatch, tmp_path, "--words-file", str(bad), words=None)
    assert code == 2 and "Traceback" not in err
    (tmp_path / ".leaks-allow").write_bytes(b"\xff\xfe\n")
    code, _, err = _run(capsys, monkeypatch, tmp_path)
    assert code == 2 and "Traceback" not in err


def test_leaks_rejects_allow_all_patterns(tmp_path, capsys, monkeypatch):
    _repo(tmp_path, {"a.md": "acmecorp\n", ".leaks-allow": "# note\n\nfine\n.*\n"})
    code, out, err = _run(capsys, monkeypatch, tmp_path)
    assert code == 2 and "allow pattern on line 4 matches everything; make it specific" in out + err
    (tmp_path / ".leaks-allow").write_text("\n# only comments\nfine\n")
    code, _, _ = _run(capsys, monkeypatch, tmp_path)
    assert code == 1


def test_leaks_symlinks_and_file_names(tmp_path, capsys, monkeypatch):
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("acmecorp\n")      # a link's target file is never read: only the link's own text
    repo = tmp_path / "r"
    repo.mkdir()
    (repo / "link.md").symlink_to("/somewhere/acmecorp/x")
    (repo / "plain.md").symlink_to(outside)
    (repo / "acmecorp-notes.md").write_text("clean\n")
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "x")
    _git(repo, "config", "user.email", "x@example.org")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "m")
    code, out, _ = _run(capsys, monkeypatch, repo)
    assert code == 1
    assert "acmecorp-notes.md: (file name)" in out and "link.md: (link target) acmecorp" in out
    assert "plain.md" not in out
    (repo / "link.md").unlink()
    (repo / "link.md").symlink_to("/nonexistent")
    assert "link.md" not in _run(capsys, monkeypatch, repo)[1]


def test_leaks_history_scans_annotated_tags(tmp_path, capsys, monkeypatch):
    _repo(tmp_path, {"a.md": "clean\n"})
    _git(tmp_path, "tag", "-a", "v1", "-m", "tag by acmecorp")
    assert _run(capsys, monkeypatch, tmp_path)[0] == 0
    code, out, _ = _run(capsys, monkeypatch, tmp_path, "--history")
    assert code == 1 and "tag v1" in out


def test_leaks_skips_the_allow_file_itself(tmp_path, capsys, monkeypatch):
    _repo(tmp_path, {".leaks-allow": "acmecorp-ok\n", "a.md": "acmecorp-ok\n"})
    code, out, _ = _run(capsys, monkeypatch, tmp_path)
    assert code == 0, out
    af = tmp_path / "custom-allow.txt"
    af.write_text("acmecorp-ok\n")
    _git(tmp_path, "add", "-A")
    code, out, _ = _run(capsys, monkeypatch, tmp_path, "--allow-file", str(af))
    assert code == 0, out


def test_leaks_prints_only_the_match(tmp_path, capsys, monkeypatch):
    _repo(tmp_path, {"a.md": "private owner text acmecorp more private text\n"})
    code, out, _ = _run(capsys, monkeypatch, tmp_path)
    assert code == 1 and "a.md:1: acmecorp" in out
    assert "private" not in out


def test_leaks_words_lines_are_wrapped_and_not_empty(tmp_path, capsys, monkeypatch):
    _repo(tmp_path, {"a.md": "clean\n"})
    code, _, err = _run(capsys, monkeypatch, tmp_path, words="acmecorp\n\njdoe\n")
    assert code == 0
    code, out, err = _run(capsys, monkeypatch, tmp_path, words="a*")
    assert code == 2 and "match everything" in out + err
    code, _, _ = _run(capsys, monkeypatch, tmp_path, words="x|y")
    assert code == 0


def test_leaks_scans_non_utf8_text_and_counts_binary(tmp_path, capsys, monkeypatch):
    _repo(tmp_path, {"l1.txt": b"caf\xe9 acmecorp\n", "p.png": b"\x89PNG\0"})
    code, out, _ = _run(capsys, monkeypatch, tmp_path)
    assert code == 1 and "l1.txt:1: acmecorp" in out
    assert "leaks: skipped 1 binary files" in out


@pytest.mark.skipif(sys.platform == "win32", reason="file names with colons exist only on POSIX")
def test_leaks_paths_with_colons(tmp_path, capsys, monkeypatch):
    _repo(tmp_path, {"a:1: b.md": "acmecorp\n"})
    assert "leaks: 1 hits in 1 files" in _run(capsys, monkeypatch, tmp_path)[1]


def test_leaks_git_failures(tmp_path, capsys, monkeypatch):
    _repo(tmp_path, {"b.md": "acmecorp\n"})
    (tmp_path / ".git" / "HEAD").write_text("garbage\n")
    code, _, err = _run(capsys, monkeypatch, tmp_path, "--history")
    assert code == 2 and "Traceback" not in err


# ---- 0.7.3: the email and internal-host patterns run in linear time (Snyk Code: ReDoS in leaks.py)

def _old_style(text: str):
    """What the plain regexes find: the linear searches must give exactly these matches."""
    return [(what, (rx.search(text) or None) and rx.search(text).span()) for what, rx in
            (("email", leaks._EMAIL), ("internal host", leaks._HOST))]


@pytest.mark.parametrize("text", [
    "mail pat@acme.io today", "x.y+z@sub.acme.co.uk", "git@github.com:a/b", "pat@example.com", "pat@db.example.org",
    "a@b", "a@b.c", "_x@acme.io", "é@acme.io", "pat@acme.io-x", "a..b@acme.io", "@acme.io", "pat@@acme.io",
    "db1.internal", "x.db1.corp:5432", "host.lan.", "_x.internal", "_x.internal.y.local", "a..b.local", "-a.home.arpa",
    "host.internals", "host.local-x", "HOST.CORP", "a.b.c.d.intranet/x", "", "no hit here", "pat@acme.internal",
])
def test_linear_patterns_match_as_the_plain_regexes(text):
    got = [(what, (rx.search(text) or None) and rx.search(text).span()) for what, rx in leaks.BUILTIN[:2]]
    assert got == _old_style(text), text


def test_random_text_matches_as_the_plain_regexes():
    import random
    rnd = random.Random(73)      # noqa: S311 - test data, not a secret
    alphabet = list("aAgit@.-_%+ é/") + ["git@", "internal", "local", ".com", "example.com", "localhost", "home.arpa"]
    for _ in range(20000):
        text = "".join(rnd.choice(alphabet) for _ in range(rnd.randint(0, 30)))
        got = [(what, (rx.search(text) or None) and rx.search(text).span()) for what, rx in leaks.BUILTIN[:2]]
        assert got == _old_style(text), repr(text)


@pytest.mark.parametrize("text", ["a." * 40000, "a-" * 40000, "x@" + "a." * 40000, "sk-" * 30000, "a@" * 40000,
                                  "_x.internal" + ".a" * 30000, "a." * 20000 + "@", "git@" * 20000])
def test_builtin_patterns_are_linear_on_long_lines(text):
    """A minified 80 KB line took 10 to 20 s per pattern before (every start rescanned the run); now well under 1 s."""
    import time
    start = time.perf_counter()
    leaks._builtin(text, [])
    assert time.perf_counter() - start < 1.0
