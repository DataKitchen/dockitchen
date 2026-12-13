"""The Settings API (Step 2.5, Task 6).

    GET  /api/settings              {reviewers, voices, image_styles, git, models, access}
    POST /api/settings/models       {writer?, judge?}: runs `dockitchen connect model --set-role` for each
    POST /api/settings/git/pull     runs `dockitchen sync --pull`
    POST /api/settings/git/push     runs `dockitchen sync --push`
    GET  /api/instructions          {workspace: null | [{kind: h|p|li, text}]}: the workspace's own instructions as text

Reviewers, voices and image styles are read-only lists (they come from the workspace and its org pack). The only
writes are the writer and judge models and Pull and Push, each a CLI command run as a subprocess. No key, token or
URL's secret part is ever read here: `access` is the backend check lines `dockitchen doctor` prints (no network call).
"""
from __future__ import annotations

import re
import subprocess
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

from dockitchen.app import bridge, events
from dockitchen.app.api.core import git_state
from dockitchen.app.routes import ApiError, Request, route
from dockitchen.setup_cli import MODEL_ID

ROLE_KEYS = {"writer": "writer", "judge": "meta-review"}      # the page's two selects -> the model role each sets
SHORT = 140


def _short(text: str) -> str:
    text = " ".join(text.split())
    if len(text) <= SHORT:
        return text
    return text[:SHORT].rsplit(" ", 1)[0].rstrip(".,;:") + "..."


def _prose(text: str) -> str:
    """The first sentence-ish line of a persona file: after its header lines (`key: value` before the first blank
    line or heading), the first line that is neither blank nor a heading."""
    lines = text.lstrip().splitlines()
    if lines and lines[0].strip() == "---":                     # front matter: its description, when it has one
        for i, ln in enumerate(lines[1:], 1):
            if ln.strip() == "---":
                for fm in lines[1:i]:
                    if fm.lower().startswith("description:"):
                        return _short(fm.split(":", 1)[1].strip().strip("\"'"))
                lines = lines[i + 1:]
                break
    for ln in lines:
        s = ln.strip()
        if not s or s.startswith("#") or re.match(r"(sees-images|engine|model)\s*:", s, re.I):
            continue
        return _short(s)
    return ""


def _walk_reviewers(node, out: set[str]) -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            if k in ("reviewers", "panel") and isinstance(v, list):      # a step's list, or review.panel
                out.update(str(x).split("/")[-1] for x in v if isinstance(x, str))
            else:
                _walk_reviewers(v, out)
    elif isinstance(node, list):
        for v in node:
            _walk_reviewers(v, out)


def _lists() -> dict:
    from dockitchen import workspace
    from dockitchen.engine import content, personas, templates_lib
    s = workspace.current()
    labels = dict(s.reviewer_labels) if s is not None else {}
    used: dict[str, list[str]] = {}
    for name in templates_lib.list_templates():
        try:
            t = templates_lib.resolve(name)
        except Exception:  # noqa: BLE001 - a template that does not load is the Templates page's to report
            continue
        found: set[str] = set()
        _walk_reviewers(t, found)
        for r in found:
            used.setdefault(r, []).append(str(t.get("label") or name))
    reviewers = []
    for p in content.listing("personas", "reviewers/*.md"):
        text = p.read_text(encoding="utf-8", errors="replace")
        reviewers.append({"label": labels.get(p.stem, p.stem), "who": _prose(text),
                          "used_by": ", ".join(sorted(used.get(p.stem, [])))})
    voices = []
    for ref, skill in personas.writer_skills().items():
        text = skill.read_text(encoding="utf-8", errors="replace")
        voices.append({"label": ref.split("/", 1)[1], "note": _prose(text), "size": len(text.split())})
    styles = []
    for name, st in templates_lib.image_style_choices().items():
        styles.append({"name": name, "label": st["label"], "note": _short(st["description"]),
                       "used_by": ", ".join(sorted(st["users"]))})
    return {"reviewers": reviewers, "voices": voices, "image_styles": styles}


def _git(root: Path, *args: str) -> str:
    p = subprocess.run(["git", "--no-optional-locks", *args], cwd=root, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=30)
    return p.stdout.strip() if p.returncode == 0 else ""


def _git_block(root: Path) -> dict:
    out = {"remote": None, **git_state(root), "last_pull": None}
    if out["branch"] is None:
        return out
    branch = out["branch"]
    remote = _git(root, "config", f"branch.{branch}.remote") or (_git(root, "remote").split() or [None])[0]
    out["remote"] = remote
    path = _git(root, "rev-parse", "--git-path", "FETCH_HEAD")
    if path:
        f = Path(path) if Path(path).is_absolute() else root / path
        try:
            out["last_pull"] = datetime.fromtimestamp(f.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
        except OSError:
            pass
    return out


def _models(root: Path) -> dict:
    from dockitchen import workspace
    from dockitchen.backends import builtin_model
    from dockitchen.backends.prices import PRICES
    s = workspace.settings(root)
    mine = s.defaults.get("models")
    mine = mine if isinstance(mine, dict) else {}
    cur = {k: str(mine.get(role) or builtin_model(role)) for k, role in ROLE_KEYS.items()}
    choices = list(PRICES)
    for v in cur.values():
        if v not in choices:
            choices.append(v)
    return {**cur, "choices": choices}


def _access() -> list[str]:
    from dockitchen.backends import check_all, format_check
    return [format_check(*row) for row in check_all()]


@route("GET", "/api/settings")
def get_settings(req: Request) -> dict:
    root = bridge.root()
    with bridge.reads():
        out = _lists()
        out["models"] = _models(root)
    out["git"] = _git_block(root)
    out["access"] = _access()
    return out


@route("POST", "/api/settings/models")
def post_models(req: Request) -> dict:
    body = req.body if isinstance(req.body, dict) else {}
    unknown = sorted(set(body) - set(ROLE_KEYS))
    if unknown:
        raise ApiError(400, f"unknown field {unknown[0]!r}; send writer and judge")
    wanted = {k: v for k, v in body.items() if v is not None}
    for k, v in wanted.items():
        if not isinstance(v, str) or not MODEL_ID.match(v):
            raise ApiError(400, f"{k} is not a model id")
    if not wanted:
        raise ApiError(400, "send writer, judge or both")
    root = bridge.root()
    with bridge.reads():
        now = _models(root)
    for k, v in wanted.items():
        if v != now[k]:
            bridge.run_cli(["connect", "model", "--set-role", f"{k}={v}"])
    events.publish("settings")
    with bridge.reads():
        return {"models": _models(root)}


def _sync(flag: str) -> dict:
    obj = bridge.run_cli(["sync", flag])
    events.publish("settings")
    return {k: obj.get(k) for k in ("lines", "branch", "pulled", "pushed", "ahead", "behind")}


@route("POST", "/api/settings/git/pull")
def git_pull(req: Request) -> dict:
    return _sync("--pull")


@route("POST", "/api/settings/git/push")
def git_push(req: Request) -> dict:
    return _sync("--push")


# -- the Instructions page's "In this workspace" section ---------------------------------------------------------------

class _Blocks(HTMLParser):
    """An HTML fragment as plain text blocks [{kind: h|p|li, text}]: tags, scripts and styles dropped, so the page
    can show it with textContent only."""
    HEADS = {"h1", "h2", "h3", "h4", "h5", "h6"}
    BLOCKS = HEADS | {"p", "li", "div", "td", "th", "blockquote", "pre", "dt", "dd", "section", "article"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[dict] = []
        self.kind = "p"
        self.buf: list[str] = []
        self.skip = 0

    def flush(self) -> None:
        text = " ".join("".join(self.buf).split())
        if text:
            self.blocks.append({"kind": self.kind, "text": text})
        self.buf = []
        self.kind = "p"

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag in self.BLOCKS or tag in ("br", "ul", "ol", "table", "tr"):
            self.flush()
            self.kind = "h" if tag in self.HEADS else "li" if tag == "li" else "p"

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCKS:
            self.flush()

    def handle_data(self, data):
        if not self.skip:
            self.buf.append(data)


def workspace_instructions(root: Path) -> list[dict] | None:
    """The workspace's own `instructions:` fragment as text blocks; None when it sets none or the file is unreadable."""
    from dockitchen import workspace
    s = workspace.settings(root)
    if s.instructions is None:
        return None
    try:
        text = Path(s.instructions).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    parser = _Blocks()
    parser.feed(text)
    parser.flush()
    return parser.blocks[:400]


@route("GET", "/api/instructions")
def get_instructions(req: Request) -> dict:
    with bridge.reads():
        return {"workspace": workspace_instructions(bridge.root())}
