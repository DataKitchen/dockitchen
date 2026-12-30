"""No DataKitchen value in the package's string constants, except what tests/leak_allowlist.txt names.

Each allowlist line is `<path>[:<lines>] | <reason> | <removed in>`, the path relative to src/dockitchen/ and the
lines a number or a range. A hit is allowed when its constant's lines overlap an entry's lines (no lines: the whole
file). This file scans the package source only, never itself."""
import ast
import json
import re
from pathlib import Path

import pytest

import dockitchen

SRC = Path(dockitchen.__file__).resolve().parent
ALLOWLIST = Path(__file__).resolve().parent / "leak_allowlist.txt"
VENDOR = re.compile(r"datakitchen|dkinternal|Pharma Post|writers/datakitchen|claude-opus-5-5")
# The product's own name and home, removed from a line before the pattern runs.
OWN_HOME = re.compile(r"DataKitchen/dockitchen|DataKitchen/example-(site|org)|datakitchen\.github\.io/dockitchen", re.I)

# The pharma audience is the workspace's (audiences, legacy_kinds): no constant or identifier in the package names it.
PHARMA = re.compile(r"pharma", re.I)

# Not vendor values: the engine's judge model is a model id, the canvas shows model ids by display name, and the
# price table is keyed by model id.
MODEL_IDS = {("engine/runner.py", "JUDGE_MODEL"), ("flow_canvas.py", "model_name"), ("backends/prices.py", "PRICES")}


def allowlist(text: str | None = None) -> list[tuple[str, int | None, int | None]]:
    out = []
    for raw in (ALLOWLIST.read_text() if text is None else text).splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        fields = [f.strip() for f in line.split("|")]
        assert len(fields) == 3 and all(fields), f"allowlist line needs <path>[:<lines>] | <reason> | <removed in>: {raw!r}"
        path, _, lines = fields[0].partition(":")
        lo = hi = None
        if lines:
            a, _, b = lines.partition("-")
            lo, hi = int(a), int(b or a)
        out.append((path, lo, hi))
    return out


def _exempt_nodes(rel: str, tree: ast.AST) -> set[int]:
    """ids of the constants under a MODEL_IDS assignment or function."""
    out: set[int] = set()
    for node in ast.walk(tree):
        name = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
        elif isinstance(node, ast.FunctionDef):
            name = node.name
        if name and (rel, name) in MODEL_IDS:
            out |= {id(n) for n in ast.walk(node)}
    return out


def hits(src: Path, entries) -> list[str]:
    out = []
    for f in sorted(src.rglob("*.py")):
        rel = f.relative_to(src).as_posix()
        tree = ast.parse(f.read_text())
        exempt = _exempt_nodes(rel, tree)
        for n in ast.walk(tree):
            if not (isinstance(n, ast.Constant) and isinstance(n.value, str) and VENDOR.search(OWN_HOME.sub("", n.value))):
                continue
            if id(n) in exempt:
                continue
            if any(p == rel and (lo is None or (n.lineno <= hi and n.end_lineno >= lo)) for p, lo, hi in entries):
                continue
            out.append(f"{rel}:{n.lineno}: {n.value[:80]!r}")
    return out


def _names(n: ast.AST) -> list[str]:
    """The identifiers a node binds or reads: names, attributes, function and class names, arguments, keywords."""
    if isinstance(n, ast.Name):
        return [n.id]
    if isinstance(n, ast.Attribute):
        return [n.attr]
    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [n.name]
    if isinstance(n, ast.arg):
        return [n.arg]
    if isinstance(n, ast.keyword) and n.arg:
        return [n.arg]
    if isinstance(n, ast.alias):
        return [n.name, n.asname or ""]
    return []


def pharma_hits(src: Path, entries) -> list[str]:
    """String constants and identifiers naming the pharma audience, less the allowlisted lines."""
    out = []
    for f in sorted(src.rglob("*.py")):
        rel = f.relative_to(src).as_posix()
        for n in ast.walk(ast.parse(f.read_text())):
            words = [n.value] if isinstance(n, ast.Constant) and isinstance(n.value, str) else _names(n)
            for w in words:
                if not PHARMA.search(w):
                    continue
                lo_n, hi_n = n.lineno, getattr(n, "end_lineno", None) or n.lineno
                if any(p == rel and (lo is None or (lo_n <= hi and hi_n >= lo)) for p, lo, hi in entries):
                    continue
                out.append(f"{rel}:{lo_n}: {w[:80]!r}")
    return out


def test_no_pharma_in_package():
    found = pharma_hits(SRC, allowlist())
    assert not found, "the pharma audience named in the package (it belongs in the workspace's audiences):\n" + \
        "\n".join(found)


def test_pharma_scan_catches_planted_names(tmp_path):
    """Not vacuous: constants and identifiers are found in any case, comments are not, the allowlist skips lines."""
    (tmp_path / "a.py").write_text('# pharma in a comment\nPHARMA_X = 1\ndef is_pharma(site_pharma):\n'
                                   '    return f(pharma=1).pharma_y\nY = "Pharma blog"\n')
    found = pharma_hits(tmp_path, [])
    assert sorted(found) == sorted(["a.py:2: 'PHARMA_X'", "a.py:3: 'is_pharma'", "a.py:3: 'site_pharma'",
                                    "a.py:4: 'pharma'", "a.py:4: 'pharma_y'", "a.py:5: 'Pharma blog'"])
    assert pharma_hits(tmp_path, allowlist("a.py:2-4 | test | never\n")) == ["a.py:5: 'Pharma blog'"]


def test_no_vendor_literals():
    found = hits(SRC, allowlist())
    assert not found, "vendor values in the package (move them to the workspace file, or allowlist them):\n" + \
        "\n".join(found)


def test_scan_catches_a_planted_literal(tmp_path):
    """The scan is not vacuous: a vendor string in a constant is found, an allowlisted one is not, a comment is not."""
    (tmp_path / "a.py").write_text('# datakitchen in a comment\nX = "writers/datakitchen-x"\n')
    (tmp_path / "b.py").write_text('def f():\n    """About claude-opus-5-5."""\n')
    assert hits(tmp_path, []) == ["a.py:2: 'writers/datakitchen-x'", "b.py:2: 'About claude-opus-5-5.'"]
    assert hits(tmp_path, allowlist("a.py | test | never\nb.py:1-2 | test | never\n")) == []
    assert hits(tmp_path, allowlist("b.py:3 | test | never\n")) == ["a.py:2: 'writers/datakitchen-x'",
                                                                     "b.py:2: 'About claude-opus-5-5.'"]


def test_allowlist_entries_exist():
    """A stale entry fails: its file is gone, or its lines run past the end of the file."""
    stale = []
    for path, lo, hi in allowlist():
        f = SRC / path
        if not f.is_file():
            stale.append(f"{path}: no such file")
        elif hi is not None and (lo > hi or hi > len(f.read_text().splitlines())):
            stale.append(f"{path}:{lo}-{hi}: past the end of the file")
    assert not stale, "stale entries in leak_allowlist.txt:\n" + "\n".join(stale)


# ---- The text scan: everything the product ships (call 8). The allowlist ends empty; a hit is fixed at its source.
ROOT = SRC.parent.parent
SHIPPED = ["src/dockitchen", "skills", "commands", "docs", ".claude-plugin", "action.yml"]
ORG_WORDS = re.compile(r"datakitchen|dkinternal|pharma|testgen|dk_brand|nbrx|\bchris\b|bergh|datakitchen\.io|"
                       r"blog_draft|answer_draft|true-stories|generate-blog-hero|context-observability", re.I)
PERSON_WORDS = re.compile(r"\bchris\b|bergh", re.I)      # the product's owner: a person, never named in what ships
# JSON fields that name the product's owner (the LICENSE/pyproject author line, repeated in the plugin manifests):
# (file, key path to the string value).
OWNER_FIELDS = {
    (".claude-plugin/plugin.json", ("author", "name")),  # plugin author: the product's owner
    (".claude-plugin/marketplace.json", ("owner", "name")),  # marketplace owner: the product's owner
    (".claude-plugin/marketplace.json", ("plugins", "*", "author", "name")),  # same plugin author, in the listing
}


def _json_hits(rel: str, text: str) -> list[str]:
    """Walk a JSON file: every string (keys too) with an org word is a hit unless its key path is in OWNER_FIELDS.
    Path indexes are written '*'. The line of the nth visit of a string is the nth line holding it, so an exempt
    occurrence is never mistaken for a hit that shares its text."""
    lines = text.splitlines()
    out = []
    seen: dict[tuple[str, bool], int] = {}

    def visit(word: str, path: tuple[str, ...], key: bool):
        n = seen[(word, key)] = seen.get((word, key), 0) + 1
        if not ORG_WORDS.search(OWN_HOME.sub("", word)) or (not key and (rel, path) in OWNER_FIELDS):
            return
        needle = re.compile(re.escape(json.dumps(word)) + (r"\s*:" if key else r"(?!\s*:)"))
        found = [i for i, ln in enumerate(lines, 1) if needle.search(ln)]
        no = found[min(n, len(found)) - 1] if found else 1
        out.append(f"{rel}:{no}: {lines[no - 1].strip()[:100]}")

    def walk(node, path):
        if isinstance(node, dict):
            for k, v in node.items():
                visit(k, path, True)
                walk(v, path + (k,))
        elif isinstance(node, list):
            for v in node:
                walk(v, path + ("*",))
        elif isinstance(node, str):
            visit(node, path, False)

    walk(json.loads(text), ())
    return out


def _is_text(f: Path) -> bool:
    try:
        f.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return False
    return b"\0" not in f.read_bytes()


# Files the text scan skips, each with its reason. plugin_host.py's docstring names an old workspace folder; the file
# can't change by a byte.
PINNED = {"src/dockitchen/engine/plugin_host.py": "byte-pinned; its hash feeds every recorded image step"}
THIRD_PARTY = "src/dockitchen/server/data/common-passwords.txt"     # public third-party list (SecLists), kept verbatim


# Apache-2.0 requires ported code to keep its attribution, and that names the source repo and the owner. The scan
# allows exactly this header, and only as line 1 of a .py file; the same text anywhere else is still a hit.
ATTRIBUTION = re.compile(
    r"^# (Ported from dataops-testgen \S+ \(Apache-2\.0, DataKitchen, Inc\.\)"
    r"|Copied from dataops-testgen-enterprise \S+ \(DataKitchen, Inc\.\)"
    r"|Adapted from DataKitchen's TestGen Enterprise \(DataKitchen, Inc\.\))$"      # the PAT code (Task 49)
)


# The one place the product spells the owner's first name: the old value of the loop keyword (now `human`), read forever
# from old recipes so recorded history replays unchanged. (file, the exact text allowed on a line)
LEGACY_ALIAS = {("src/dockitchen/engine/branches.py", 'LEGACY_PICKS = {"chris": "human"}')}


def _allowed_alias(rel: str, line: str) -> bool:
    return any(rel == f and line.strip().startswith(text) for f, text in LEGACY_ALIAS)


# The page about who built the product and why (docs/explanation/why-we-built-it.md), and the install page's "who
# supports it" line, name the company, its public website and its public open source products (DataOps TestGen,
# DataOps Observability), and nothing else on the org list: no person, no internal tool, no customer.
ORIGIN_PAGE = "docs/explanation/why-we-built-it.md"
COMPANY_PAGES = {ORIGIN_PAGE, "docs/how-to/install-on-your-laptop.md"}
COMPANY = re.compile(r"DataOps (TestGen|Observability)|datakitchen\.io(/[\w/-]*)?|datakitchen", re.I)


def _company_only(rel: str, line: str) -> bool:
    return rel in COMPANY_PAGES and not ORG_WORDS.search(COMPANY.sub("", OWN_HOME.sub("", line)))


def shipped_hits(root: Path, folders=SHIPPED) -> list[str]:
    out = []
    for folder in folders:
        assert (root / folder).exists(), f"{folder} is gone: the scan would shrink (update SHIPPED if it was renamed)"
        top = root / folder
        for f in sorted(top.rglob("*")) if top.is_dir() else [top]:
            if not f.is_file() or "__pycache__" in f.parts or not _is_text(f):
                continue
            rel = f.relative_to(root).as_posix()
            if rel in PINNED or rel == THIRD_PARTY:
                continue
            if f.suffix == ".json":
                out += _json_hits(rel, f.read_text())
                continue
            for no, line in enumerate(f.read_text().splitlines(), 1):
                if no == 1 and f.suffix == ".py" and ATTRIBUTION.match(line):
                    continue
                if ORG_WORDS.search(OWN_HOME.sub("", line)) and not _allowed_alias(rel, line) and not _company_only(rel, line):
                    out.append(f"{rel}:{no}: {line.strip()[:100]}")
    return out


def test_no_org_words_in_shipped_files():
    found = shipped_hits(ROOT)
    assert not found, "organization words in what the product ships (rewrite to acme/neutral):\n" + "\n".join(found)


def test_no_person_names_in_product():
    """Task 11b: no template, page, skill, doc or message names the product's owner (the alias `chris` is read from
    old recipes by code that spells it in a way this scan allows: see engine/branches.py LEGACY_PICKS)."""
    found = [h for h in shipped_hits(ROOT) if PERSON_WORDS.search(h.split(": ", 1)[1])]
    assert not found, "a person's name in what the product ships:\n" + "\n".join(found)


def test_the_legacy_alias_allowlist_is_one_exact_entry():
    """One allowlisted line: the constant in branches.py, and the file really holds it (a stale entry fails)."""
    ((f, text),) = LEGACY_ALIAS
    assert any(ln.strip().startswith(text) for ln in (ROOT / f).read_text().splitlines())
    assert _allowed_alias(f, text) and not _allowed_alias("src/dockitchen/engine/cli.py", text)
    assert not _allowed_alias(f, 'x = "chris"')


def test_templates_are_scanned():
    tpl = ROOT / "src/dockitchen/engine/templates"
    assert any(tpl.glob("*.md")) and "src/dockitchen" in SHIPPED


def test_shipped_scan_catches_planted_words(tmp_path):
    """Not vacuous: words in any text file are found, the product's own home and owner fields are not, binary is skipped."""
    (tmp_path / "docs").mkdir()
    (tmp_path / ".claude-plugin").mkdir()
    (tmp_path / "docs" / "a.md").write_text("see DataKitchen/dockitchen and TestGen\nclean\nNBRX here\nclass PharmaBlog\ndk_brand_x\n")
    (tmp_path / "docs" / "p.png").write_bytes(b"\x89PNG\0datakitchen")
    (tmp_path / "docs" / "__pycache__").mkdir()
    (tmp_path / "docs" / "__pycache__" / "x.txt").write_text("pharma")
    (tmp_path / ".claude-plugin" / "plugin.json").write_text(
        '{\n"author": {"name": "DataKitchen"},\n"description": "DataKitchen tool",\n"keywords": ["DataKitchen"],\n'
        '"DataKitchen": 1,\n"homepage": "https://github.com/DataKitchen/dockitchen"\n}')
    assert shipped_hits(tmp_path, ["docs", ".claude-plugin"]) == [
        "docs/a.md:1: see DataKitchen/dockitchen and TestGen", "docs/a.md:3: NBRX here",
        "docs/a.md:4: class PharmaBlog", "docs/a.md:5: dk_brand_x",
        '.claude-plugin/plugin.json:3: "description": "DataKitchen tool",',
        '.claude-plugin/plugin.json:4: "keywords": ["DataKitchen"],',
        '.claude-plugin/plugin.json:5: "DataKitchen": 1,']


def test_shipped_scan_fails_on_a_missing_folder(tmp_path):
    with pytest.raises(AssertionError, match="is gone"):
        shipped_hits(tmp_path, ["docs"])


def test_vendor_scan_allows_own_home_url(tmp_path):
    """The product's own home URLs are cut out before the vendor words run; a writer path is still a hit."""
    (tmp_path / "a.py").write_text('URL = "https://github.com/DataKitchen/example-site.git"\n'
                                   'ORG = "https://github.com/DataKitchen/example-org"\n')
    assert hits(tmp_path, []) == []
    (tmp_path / "b.py").write_text('X = "writers/datakitchen-x"\n')
    assert hits(tmp_path, []) == ["b.py:1: 'writers/datakitchen-x'"]


def test_pinned_exemptions_are_byte_pinned_and_still_needed():
    """Each skipped file is one tests/test_imports.py pins, and still holds an org word (else drop the exemption)."""
    pins = (ROOT / "tests" / "test_imports.py").read_text()
    for rel, reason in PINNED.items():
        assert reason and Path(rel).name in pins, rel
        assert ORG_WORDS.search((ROOT / rel).read_text()), f"{rel} is clean now: drop its PINNED entry"


def test_shipped_scan_catches_the_website_words(tmp_path):
    """Step 2.2b Task 11: the publisher names, the voice reference file and the hero script of one organization."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("blog_draft\nanswer_draft\nreferences/true-stories.md\n"
                                            "scripts/generate-blog-hero.mjs\nsee example.io\n")
    assert [h.split(": ", 1)[1] for h in shipped_hits(tmp_path, ["docs"])] == [
        "blog_draft", "answer_draft", "references/true-stories.md", "scripts/generate-blog-hero.mjs"]


def test_attribution_header_is_allowed_on_line_one_only(tmp_path):
    ok = "# Ported from dataops-testgen testgen/common/x.py (Apache-2.0, DataKitchen, Inc.)"
    (tmp_path / "a.py").write_text(ok + "\nX = 1\n")
    (tmp_path / "b.py").write_text("X = 1\n" + ok + "\n")
    (tmp_path / "c.py").write_text(ok + " and more words\n")
    (tmp_path / "d.md").write_text(ok + "\n")
    found = shipped_hits(tmp_path, ["a.py", "b.py", "c.py", "d.md"])
    assert [h.split(":")[0] for h in found] == ["b.py", "c.py", "d.md"]


# ---- Google sign-in (Step 2.6 Task 27): the client secret, the code, the ID token and the PKCE verifier never reach a
# log, print or audit call. The runtime check is tests/server/test_google.py::test_google_secrets_never_logged_or_stored.

GOOGLE_FILES = ("server/google.py", "server/signin.py")
GOOGLE_SECRET_NAMES = {"client", "client_secret", "secret", "id_token", "code", "verifier", "fields", "value",
                       "body", "token"}
_SINK_OWNERS = {"LOG", "logging", "logger", "audit"}


def _is_sink(call: ast.Call) -> bool:
    f = call.func
    if isinstance(f, ast.Name):
        return f.id in ("print", "warn")
    return isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in _SINK_OWNERS


def secret_sink_hits(src: Path, files=GOOGLE_FILES) -> list[str]:
    """Calls to a logger, `print` or `audit.*` whose arguments read a variable named like a Google secret."""
    out = []
    for rel in files:
        for call in ast.walk(ast.parse((src / rel).read_text())):
            if not (isinstance(call, ast.Call) and _is_sink(call)):
                continue
            for arg in [*call.args, *(k.value for k in call.keywords)]:
                for n in ast.walk(arg):
                    if isinstance(n, ast.Name) and n.id in GOOGLE_SECRET_NAMES:
                        out.append(f"{rel}:{call.lineno}: {n.id}")
    return out


def test_google_secrets_reach_no_log_or_audit():
    found = secret_sink_hits(SRC)
    assert not found, "a Google secret passed to a log, print or audit call:\n" + "\n".join(found)


def test_google_secret_scan_catches_planted_names(tmp_path):
    (tmp_path / "g.py").write_text('LOG.info("x %s", code)\naudit.record(s, "signin", a, t=id_token[:4])\n'
                                   'audit.record(s, "signin_failed", a, reason=e.code)\nprint(client)\n')
    assert secret_sink_hits(tmp_path, ("g.py",)) == ["g.py:1: code", "g.py:2: id_token", "g.py:4: client"]


# ---- Every tracked file (0.6 Part A): the repo is public, so no internal operating detail anywhere in it, tests and
# CI included. Internal hosts, tailnet names, home folders, Slack ids, live-looking tokens. Customer names come from
# the DOCKITCHEN_LEAK_WORDS secret (one per line), kept out of this public file; without it that part is skipped.
INTERNAL = {
    "internal host": re.compile(r"\b[a-z0-9-]+\.datakitchen\.io\b", re.I),
    "tailnet name": re.compile(r"\.ts\.net\b|\btail[0-9a-f]{6,}\b"),
    "home folder": re.compile(r"/Users/(?!(?:me|you|someone|jo\.acmecorp)\b)[A-Za-z][^/\s\"'`)]*"),
    "Slack id": re.compile(r"\b[CGU]0[A-Z0-9]{8,10}\b"),
    "token": re.compile(r"\bxox[abpr]-[0-9]{6,}|\bghp_[A-Za-z0-9]{30,}|\bAKIA[0-9A-Z]{16}\b|"
                        r"\bsk-ant-(?:api|oat)\d\d-[A-Za-z0-9_-]{40,}"),
}
TRACKED_SKIP = {THIRD_PARTY, "uv.lock"}


def _tracked(root: Path) -> list[str]:
    import subprocess
    out = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True).stdout
    return [p for p in out.decode().split("\0") if p]


def internal_hits(root: Path, files: list[str], words: list[str]) -> list[str]:
    pats = dict(INTERNAL)
    if words:
        pats["listed name"] = re.compile(r"\b(?:" + "|".join(map(re.escape, words)) + r")\b", re.I)
    out = []
    for rel in files:
        f = root / rel
        if rel in TRACKED_SKIP or not f.is_file() or not _is_text(f):
            continue
        for no, line in enumerate(f.read_text(errors="replace").splitlines(), 1):
            for label, pat in pats.items():
                if pat.search(line):
                    out.append(f"{rel}:{no}: {label}")
    return out


def _leak_words() -> list[str]:
    import os
    return [w.strip() for w in os.environ.get("DOCKITCHEN_LEAK_WORDS", "").splitlines() if w.strip()]


def test_no_internal_detail_in_tracked_files():
    if not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    found = internal_hits(ROOT, _tracked(ROOT), _leak_words())
    assert not found, "internal detail in a tracked file (the repo is public):\n" + "\n".join(found)


def test_internal_scan_catches_planted_detail(tmp_path):
    # Planted values are built from pieces, so this file passes its own scan.
    host, tail, home, slack, tok = "dk." + "datakitchen.io", "tail" + "1a2b3c.ts" + ".net", "/Us" + "ers/jane.doe", \
        "C0" + "ABCDEF123", "xo" + "xb-123456789-x"
    (tmp_path / "a.md").write_text(f"see https://{host}/x\nmac.{tail}\n{home}/x\nchannel {slack}\n{tok}\n"
                                   "/Users/me/acme-pack\nAcme Pharma Corp\nhttps://datakitchen.io/ and DataKitchen/dockitchen\n")
    found = internal_hits(tmp_path, ["a.md"], ["Acme Pharma"])
    assert found == ["a.md:1: internal host", "a.md:2: tailnet name", "a.md:3: home folder", "a.md:4: Slack id",
                     "a.md:5: token", "a.md:7: listed name"]


def test_the_origin_page_may_name_the_company_and_nothing_else(tmp_path):
    """The why-we-built-it page names the company and its website; an internal word on it is still caught."""
    page = tmp_path / ORIGIN_PAGE
    page.parent.mkdir(parents=True)
    page.write_text("The company publishes a lot.\nDataKitchen writes on datakitchen.io/answers/x/.\n")
    assert shipped_hits(tmp_path, ["docs"]) == []
    page.write_text("DataKitchen runs " + "Test" + "Gen here.\n")
    assert len(shipped_hits(tmp_path, ["docs"])) == 1
    page.write_text("The company behind the open source DataOps " + "Test" + "Gen and DataOps Observability.\n")
    assert shipped_hits(tmp_path, ["docs"]) == []
    other = tmp_path / "docs/how-to/other.md"
    other.parent.mkdir(parents=True)
    other.write_text("The company behind the open source DataOps " + "Test" + "Gen.\n")
    assert len(shipped_hits(tmp_path, ["docs"])) == 1
