"""The index repo's CI, and the sample an author adds to an entry. Run as a module, not a `dockitchen` command, and
with `-I` in an index repo's checkout, so a file planted in the checkout (a `yaml.py`) is never imported:

    python -I -m dockitchen.packs.index_ci check <index-folder> [--base <folder>] [--only NAME ...] [--offline]
    python -I -m dockitchen.packs.index_ci stale <index-folder> --issues issues.json [--today YYYY-MM-DD] [--write]
    python -I -m dockitchen.packs.index_ci plugins <index-folder> [--run]
    python -I -m dockitchen.packs.index_ci sample <pack-folder> [--entry entries/<name>.yaml] [--yes]

`check` is what every index pull request runs (index/.github/workflows/check-entries.yml): the root file and each
entry against the schema; then, per pack entry, that its repo answers, that it has a release tag, and that the newest
tag passes the pack rules (safe fetch runs the allowlist, as `pack check` does, and the pack must name itself as the
entry does); per plugin entry, that its source repo answers. With `--base` (the target branch's copy) a change of repo,
source, package or maintainer is flagged for a second look; a maintainer change is expected on an unmaintained entry
(a takeover). Exit 1 on a problem; flags alone don't fail, they go to the job summary.

`stale` is the 90-day rule (unmaintained.yml, weekly): `issues.json` is `gh issue list --label breakage --state open
--json number,title,createdAt,comments,url`. An issue's title starts with the entry's name and a colon (the issue form
does that). An open report older than 90 days with no comment from the entry's maintainer marks the entry
`status: unmaintained` (with `reason` and `since`); `--write` edits the files, for the workflow's pull request.

`plugins` is the weekly check of indexed plugins (weekly-plugins.yml): with `--run`, each active plugin entry is
installed into its own virtual environment with the newest DocKitchen and its contract checks run
(`dockitchen plugin check`). Without `--run` it lists what it would do.

`sample` runs each reviewer and voice of a pack on DocKitchen's built-in sample text (sample-text.md): one model call
each, through the person's own writer model. Without `--yes` it only says how many calls it would make. With
`--entry` the samples go into that entry file (`samples:`, `sample_model:`, `sample_tag:`); else they are printed as
YAML to paste.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

import yaml

from . import PackError, index

STALE_DAYS = 90
SAMPLE_TEXT = Path(__file__).with_name("sample-text.md")
MAX_SAMPLE = 1500
SAMPLE_KINDS = ("reviewers", "writers")


# -- check ----------------------------------------------------------------------------------------------------------

def check(folder: str | Path, base: str | Path | None = None, only: list[str] | None = None,
          offline: bool = False) -> tuple[list[str], list[str]]:
    """(problems, flags) for an index folder."""
    folder = Path(folder)
    try:
        idx = index.read_folder(folder)
    except PackError as e:
        return [str(e)], []
    problems = list(idx.problems)
    flags: list[str] = []
    old: dict[str, dict] = {}
    if base is not None and Path(base).is_dir():
        try:
            old = {e["name"]: e for e in index.read_folder(base).entries}
        except PackError:
            old = {}
    for e in idx.entries:
        name = e["name"]
        if only and name not in only:
            continue
        problems += _status_problems(e)
        if base is not None:
            flags += _changes(e, old.get(name))
        if offline or e.get("status") == "withdrawn":
            continue
        problems += _pack_problems(e) if e["kind"] == "pack" else _plugin_problems(e)
    return problems, flags


def _status_problems(e: dict) -> list[str]:
    where = f"entries/{e['name']}.yaml"
    if e.get("status") in ("unmaintained", "withdrawn") and not e.get("since"):
        return [f"{where}: status {e['status']} needs since: YYYY-MM-DD"]
    return []


def _changes(new: dict, old: dict | None) -> list[str]:
    name = new["name"]
    if old is None:
        return [f"{name}: a new {new['kind']} entry (maintainer {new['maintainer']})"]
    out = []
    for key in ("repo", "source", "package"):
        if old.get(key) != new.get(key):
            out.append(f"{name}: {key} changed from {old.get(key)!r} to {new.get(key)!r}: check the new owner")
    if old.get("maintainer") != new.get("maintainer"):
        why = "a takeover of an unmaintained entry" if old.get("status") == "unmaintained" else "check with the old one"
        out.append(f"{name}: maintainer changed from {old.get('maintainer')} to {new.get('maintainer')} ({why})")
    if old.get("kind") != new.get("kind"):
        out.append(f"{name}: kind changed from {old.get('kind')} to {new.get('kind')}")
    return out


def _pack_problems(e: dict) -> list[str]:
    where = f"entries/{e['name']}.yaml"
    try:
        tags = index.remote_tags(e["repo"])
    except PackError as err:
        return [f"{where}: the repo doesn't answer: {err}"]
    got = index.newest(tags)
    if got is None:
        return [f"{where}: {e['repo']} has no release tag (v1.0.0 or 1.0.0); tag one so people can add it"]
    tag, _commit = got
    from . import fetch, manifest
    try:
        f = fetch.fetch(e["repo"], tag, e["name"])
    except PackError as err:
        return [f"{where}: tag {tag} fails the pack rules: {err}"]
    out = []
    data = manifest.read(f.root)
    if str(data.get("licence")) != str(e["licence"]):
        out.append(f"{where}: licence is {e['licence']} but the pack at {tag} says {data.get('licence')}")
    for key in (e.get("samples") or {}):
        group, item = key.split("/", 1)
        if item not in (data.get("contents") or {}).get(group, []):
            out.append(f"{where}: samples: {key} is not in the pack at {tag}")
    return out


def _plugin_problems(e: dict) -> list[str]:
    where = f"entries/{e['name']}.yaml"
    try:
        index.remote_tags(e["source"])
    except PackError as err:
        return [f"{where}: the source repo doesn't answer: {err}"]
    if e["package"] != f"dockitchen-{e['name']}":
        return [f"{where}: a plugin named {e['name']} is the package dockitchen-{e['name']}, not {e['package']}"]
    return []


# -- stale: the 90-day rule -----------------------------------------------------------------------------------------

def stale(folder: str | Path, issues: list[dict], today: dt.date | None = None) -> list[tuple[str, dict, str]]:
    """[(entry file, the entry with status unmaintained, why)] for each active entry with an open breakage report
    older than STALE_DAYS that its maintainer never commented on."""
    today = today or dt.date.today()
    folder = Path(folder)
    idx = index.read_folder(folder)
    by_name = {e["name"]: e for e in idx.entries}
    out = []
    done = set()
    for issue in sorted(issues, key=lambda i: str(i.get("createdAt", ""))):
        title = str(issue.get("title", ""))
        name = title.split(":", 1)[0].strip().lower() if ":" in title else ""
        e = by_name.get(name)
        if e is None or name in done or e.get("status", "active") != "active":
            continue
        try:
            opened = dt.date.fromisoformat(str(issue.get("createdAt", ""))[:10])
        except ValueError:
            continue
        if (today - opened).days < STALE_DAYS:
            continue
        who = str(e["maintainer"]).lower()
        if any(str((c.get("author") or {}).get("login", "")).lower() == who for c in issue.get("comments") or []):
            continue
        why = f"no answer from {e['maintainer']} to breakage report #{issue.get('number')} in {STALE_DAYS} days"
        new = {k: v for k, v in e.items()}
        new.update(status="unmaintained", reason=why, since=today.isoformat())
        out.append((f"{index.ENTRIES}/{name}.yaml", new, why))
        done.add(name)
    return out


def write_entry(path: Path, data: dict) -> None:
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=120), encoding="utf-8")


# -- plugins: the weekly check --------------------------------------------------------------------------------------

Runner = Callable[[list[str]], subprocess.CompletedProcess]


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=900)


def plugin_plan(folder: str | Path) -> list[dict]:
    """[{name, package, kinds}] for each plugin entry that isn't withdrawn."""
    idx = index.read_folder(folder)
    return [{"name": e["name"], "package": e["package"], "kinds": list(e.get("plugin_kinds") or [])}
            for e in idx.entries if e["kind"] == "plugin" and e.get("status") != "withdrawn"]


def check_plugins(folder: str | Path, run: Runner = _run, dockitchen: str = "dockitchen") -> list[dict]:
    """Install each indexed plugin into its own venv with `dockitchen` (a pip requirement) and run its contract
    checks. [{name, package, ok, output}]."""
    from dockitchen.plugins import registry
    results = []
    for p in plugin_plan(folder):
        with tempfile.TemporaryDirectory(prefix="dk-plugin-") as tmp:
            venv = Path(tmp) / "venv"
            bin_dir = venv / ("Scripts" if os.name == "nt" else "bin")
            steps = [[sys.executable, "-m", "venv", str(venv)],
                     [str(bin_dir / "python"), "-m", "pip", "install", "--quiet", dockitchen, p["package"]]]
            kinds = [k for k in p["kinds"] if k in registry.KINDS] or [None]
            for k in kinds:
                steps.append([str(bin_dir / "dockitchen"), "plugin", "check", p["name"], *(["--kind", k] if k else [])])
            ok, out = True, []
            for cmd in steps:
                r = run(cmd)
                out.append(f"$ {' '.join(cmd[-4:])}\n{(r.stdout or '')[-2000:]}{(r.stderr or '')[-2000:]}")
                if r.returncode != 0:
                    ok = False
                    break
            results.append({"name": p["name"], "package": p["package"], "ok": ok, "output": "\n".join(out)})
    return results


# -- sample ---------------------------------------------------------------------------------------------------------

def sample_targets(pack: str | Path) -> list[tuple[str, str]]:
    """[(`reviewers/x` or `writers/y`, the persona's text)] for a pack folder's reviewers and voices that use a model
    (an `engine:` reviewer makes no model call, so it has no sample)."""
    from . import manifest
    pack = Path(pack)
    data = manifest.read(pack)
    out = []
    for name in (data.get("contents") or {}).get("reviewers", []):
        f = pack / "personas" / "reviewers" / f"{name}.md"
        if f.is_file():
            text = f.read_text(encoding="utf-8")
            if not any(ln.strip().lower().startswith("engine:") for ln in text.splitlines()[:5]):
                out.append((f"reviewers/{name}", text))
    for name in (data.get("contents") or {}).get("writers", []):
        f = pack / "personas" / "writers" / name / "SKILL.md"
        if f.is_file():
            out.append((f"writers/{name}", f.read_text(encoding="utf-8")))
    return out[:12]


def _prompt(kind: str, persona: str) -> str:
    if kind == "reviewers":
        return (f"{persona.strip()}\n\n---\nYou are reviewing a short sample text so people can see how you review. "
                "Give your three most useful points, one short paragraph each. Plain text, no preamble.")
    return (f"{persona.strip()}\n\n---\nRewrite the short sample text in this voice so people can hear it. Keep its "
            "facts and roughly its length. Plain text, no preamble.")


def make_samples(pack: str | Path) -> tuple[dict[str, str], str]:
    """({key: sample}, the model used): one model call per reviewer and voice."""
    from dockitchen import backends
    text = SAMPLE_TEXT.read_text(encoding="utf-8")
    model = backends.resolve_model("writer")
    backend, call_model = backends.backend_for(model)
    out = {}
    for key, persona in sample_targets(pack):
        got = backend.complete(_prompt(key.split("/")[0], persona), f"# The sample text\n\n{text}", call_model)
        s = " ".join(got.text.split()) if len(got.text) > MAX_SAMPLE else got.text.strip()
        out[key] = s[:MAX_SAMPLE].strip()
    return out, model


def _pack_tag(pack: Path) -> str:
    try:
        p = subprocess.run(["git", "-C", str(pack), "describe", "--tags", "--exact-match"], capture_output=True,
                           text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return p.stdout.strip() if p.returncode == 0 else ""


# -- the command ----------------------------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dockitchen.packs.index_ci",
                                 description="The DocKitchen index's CI checks, and an entry's samples.")
    sp = ap.add_subparsers(dest="action", required=True)
    c = sp.add_parser("check", help="check the index's entries")
    c.add_argument("folder")
    c.add_argument("--base", help="the target branch's copy of the index: flags repo and maintainer changes")
    c.add_argument("--only", nargs="*", help="only these entries (the ones a pull request changed)")
    c.add_argument("--offline", action="store_true", help="the schema only: no repo is asked")
    s = sp.add_parser("stale", help="mark entries unmaintained under the 90-day rule")
    s.add_argument("folder")
    s.add_argument("--issues", required=True, help="gh issue list --json number,title,createdAt,comments,url output")
    s.add_argument("--today", help="YYYY-MM-DD (default: today)")
    s.add_argument("--write", action="store_true", help="edit the entry files")
    p = sp.add_parser("plugins", help="install each indexed plugin and run its contract checks")
    p.add_argument("folder")
    p.add_argument("--run", action="store_true", help="do it (else list what it would do)")
    p.add_argument("--dockitchen", default="dockitchen", help="the DocKitchen pip requirement to test against")
    m = sp.add_parser("sample", help="make a pack's samples for its index entry (one model call per persona)")
    m.add_argument("pack")
    m.add_argument("--entry", help="the entry file to write the samples into")
    m.add_argument("--yes", action="store_true", help="make the model calls")
    a = ap.parse_args(argv)
    if a.action == "check":
        return _cmd_check(a)
    if a.action == "stale":
        return _cmd_stale(a)
    if a.action == "plugins":
        return _cmd_plugins(a)
    return _cmd_sample(a)


def _summary(lines: list[str]) -> None:
    f = os.environ.get("GITHUB_STEP_SUMMARY")
    if f and lines:
        with open(f, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")


def _cmd_check(a) -> int:
    problems, flags = check(a.folder, a.base, a.only, a.offline)
    for p in problems:
        print(f"problem: {p}")
    for f in flags:
        print(f"second look: {f}")
    _summary(["## Index check", *[f"- problem: {p}" for p in problems], *[f"- second look: {f}" for f in flags]])
    if not problems:
        print("index: ok")
    return 1 if problems else 0


def _cmd_stale(a) -> int:
    issues = json.loads(Path(a.issues).read_text(encoding="utf-8"))
    today = dt.date.fromisoformat(a.today) if a.today else None
    marked = stale(a.folder, issues if isinstance(issues, list) else [], today)
    for rel, data, why in marked:
        print(f"{rel}: unmaintained ({why})")
        if a.write:
            write_entry(Path(a.folder) / rel, data)
    if not marked:
        print("no entry is past the 90-day rule")
    return 0


def _cmd_plugins(a) -> int:
    if not a.run:
        for p in plugin_plan(a.folder):
            print(f"{p['name']}: pip install {p['package']}; dockitchen plugin check {p['name']} "
                  f"({', '.join(p['kinds'])})")
        return 0
    results = check_plugins(a.folder, dockitchen=a.dockitchen)
    for r in results:
        print(f"{'ok  ' if r['ok'] else 'FAIL'} {r['name']} ({r['package']})")
        if not r["ok"]:
            print(r["output"])
    _summary(["## Weekly plugin check", *[f"- {'ok' if r['ok'] else 'FAIL'}: {r['name']} ({r['package']})"
                                           for r in results]])
    return 0 if all(r["ok"] for r in results) else 1


def _cmd_sample(a) -> int:
    pack = Path(a.pack).expanduser()
    targets = sample_targets(pack)
    if not targets:
        print("the pack has no reviewer or voice to sample")
        return 0
    if not a.yes:
        print(f"{len(targets)} model call(s), one per persona: {', '.join(k for k, _ in targets)}. "
              "Run again with --yes to make them.")
        return 0
    samples, model = make_samples(pack)
    extra = {"samples": samples, "sample_model": model}
    if tag := _pack_tag(pack):
        extra["sample_tag"] = tag
    if a.entry:
        f = Path(a.entry)
        data = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        data.update(extra)
        problems = index.entry_problems(data, f.name)
        if problems:
            raise SystemExit("; ".join(problems))
        write_entry(f, data)
        print(f"{f}: {len(samples)} sample(s) written")
    else:
        print(yaml.safe_dump(extra, sort_keys=False, allow_unicode=True, width=120), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
