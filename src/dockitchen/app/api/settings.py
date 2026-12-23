"""The Settings API (Step 2.5, Task 6).

    GET  /api/settings              {reviewers, voices, image_styles, git, models, access}; on a laptop-mode server
                                    `models.ai_model` is {id, label} of the chosen provider (null before one)
    POST /api/settings/models       {writer?, judge?}: runs `dockitchen connect model --set-role` for each. On a server
                                    (`dockitchen serve`) the models are the server's setting: only an admin may change
                                    them (403 and a `denied` audit row for anyone else), the change is checked as the
                                    config file's models are (allowed backend, priced model, same backend), kept in the
                                    state folder for every job, and audited as `settings_changed`
    POST /api/settings/git/pull     runs `dockitchen sync --pull`
    POST /api/settings/git/push     runs `dockitchen sync --push`
    POST /api/settings/item         {kind, name} -> {kind, name, text, sha}: a reviewer, voice or image style's text
    POST /api/settings/item/save    {kind, name, text, base_sha} -> {kind, name, commit, pushed, note?}: runs
                                    `dockitchen template apply-edit` with a *_save record (the text goes in its file)
    GET  /api/instructions          {workspace: null | [{kind: h|p|li, text}]}: the workspace's own instructions as text

Reviewers, voices and image styles come from the workspace and its org pack. Each can be edited on the page: its
text (a reviewer's persona file, a voice's SKILL.md, an image style's YAML) is saved by `template apply-edit`, the
same command a canvas uses, which checks the text, refuses a file changed since the page read it (base_sha) and
commits it. The models and Pull and Push are CLI commands too; every write is a subprocess. No key, token or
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
        if not s or s.startswith("#") or re.match(r"(sees-images|web|engine|model)\s*:", s, re.I):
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
        reviewers.append({"name": p.stem, "label": labels.get(p.stem, p.stem), "who": _prose(text),
                          "used_by": ", ".join(sorted(used.get(p.stem, [])))})
    voices = []
    for ref, skill in personas.writer_skills().items():
        text = skill.read_text(encoding="utf-8", errors="replace")
        voices.append({"name": ref, "label": ref.split("/", 1)[1], "note": _prose(text), "size": len(text.split())})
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


def _choices(backend: str, laptop: bool = False) -> list[str]:
    """The priced models (backends/prices.py) `backend` can run: litellm runs every one (on a laptop, those of the
    providers it has a key for); any other backend only the bare model ids, never a litellm `<provider>/` one."""
    import os

    from dockitchen.backends.prices import PRICES
    if backend != "litellm":
        return [m for m in PRICES if "/" not in m]
    if not laptop:
        return list(PRICES)
    from dockitchen import providers
    have = {p.id for p in providers.PROVIDERS.values() if p.key_name and os.environ.get(p.key_name)}
    return [m for m in PRICES if (m.split("/", 1)[0] if "/" in m else "anthropic") in have]


def _models(root: Path) -> dict:
    from dockitchen import workspace
    from dockitchen.backends import builtin_model, default_backend_name
    s = workspace.settings(root)
    mine = s.defaults.get("models")
    mine = mine if isinstance(mine, dict) else {}
    cur = {k: str(mine.get(role) or builtin_model(role)) for k, role in ROLE_KEYS.items()}
    choices = _choices(default_backend_name())
    for v in cur.values():
        if v not in choices:
            choices.append(v)
    return {**cur, "choices": choices}


def _access() -> list[str]:
    from dockitchen.backends import check_all, format_check
    return [format_check(*row) for row in check_all()]


def _server_models(req: Request) -> dict:
    """The server's models for the page: what each role gets now, who may change them (`editable`)."""
    import dataclasses

    from dockitchen.backends import builtin_model
    from dockitchen.server import settings_models
    from dockitchen.server.config import resolved_backend
    cfg = req.server.cfg
    setting = settings_models.effective(cfg)
    cur = {k: settings_models.model_for(setting, role) for k, role in ROLE_KEYS.items()}
    laptop = bool(getattr(cfg, "laptop", False))
    choices = _choices(resolved_backend(dataclasses.replace(cfg, models=setting)), laptop)
    for v in (*cur.values(), *(() if laptop else (builtin_model("writer"),))):
        if v not in choices:
            choices.append(v)
    out = {**cur, "choices": choices, "server": True, "editable": req.account.role == "admin"}
    if laptop:                  # 0.5.3: the "AI model" card (absent on every other server, as in 0.5.2)
        from dockitchen.app.api.setup import current_provider
        out["ai_model"] = current_provider(cfg)
    return out


@route("GET", "/api/settings")
def get_settings(req: Request) -> dict:
    root = bridge.root()
    with bridge.reads():
        out = _lists()
        out["models"] = _server_models(req) if req.account is not None else _models(root)
    out["git"] = _git_block(root)
    out["access"] = _access()
    return out


def _post_server_models(req: Request, wanted: dict) -> dict:
    from dockitchen.server import audit, db, settings_models
    cfg = req.server.cfg
    was = _server_models(req)
    changes = {ROLE_KEYS[k]: v for k, v in wanted.items() if v != was[k]}
    if changes:
        try:
            settings_models.set_roles(cfg, changes)
        except ValueError as e:
            raise ApiError(400, str(e)) from None
        with db.session() as s:
            audit.record(s, "settings_changed", req.account, what="models",
                         changes={role: {"from": was[k], "to": v} for k, v in wanted.items()
                                  if (role := ROLE_KEYS[k]) in changes})
    events.publish("settings")
    return {"models": _server_models(req)}


@route("POST", "/api/settings/models", role="admin")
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
    if req.account is not None:
        return _post_server_models(req, wanted)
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


KINDS = ("reviewer", "voice", "image_style")
ITEM_MAX = 300000


def _item(kind: str, name: str) -> dict:
    """{kind, name, text, sha} of one reviewer, voice or image style; ApiError 404 when there is none."""
    from dockitchen.engine import content
    from dockitchen.engine import templates_lib as tl
    if kind == "reviewer":
        if name not in tl.reviewer_choices():
            raise ApiError(404, f"There is no reviewer {name}.")
        f = content.find("personas", f"reviewers/{name}.md")
        text = f.read_text(encoding="utf-8", errors="replace")
    elif kind == "voice":
        voices = tl.voice_choices()
        if name not in voices:
            raise ApiError(404, f"There is no voice {name}.")
        from dockitchen.engine.personas import writer_skill
        f, text = writer_skill(name), voices[name]["text"]
    else:
        if name not in tl.list_image_styles():
            raise ApiError(404, f"There is no image style {name}.")
        f = content.find("templates", tl.image_style_path(name))
        text = f.read_text(encoding="utf-8", errors="replace")
    try:
        where = Path(f).resolve().relative_to(bridge.root().resolve()).as_posix()
    except ValueError:                       # a pack file outside the workspace: its name only, never a home path
        where = Path(f).name
    return {"kind": kind, "name": name, "text": text, "sha": tl.sha(text), "path": where}


def _kind_name(body: dict) -> tuple[str, str]:
    kind, name = body.get("kind"), body.get("name")
    if kind not in KINDS:
        raise ApiError(400, "kind must be reviewer, voice or image_style")
    if not isinstance(name, str) or not re.fullmatch(r"(writers/)?[a-z0-9][a-z0-9-]{0,80}", name):
        raise ApiError(400, "name is not valid")
    return kind, name


@route("POST", "/api/settings/item")
def get_item(req: Request) -> dict:
    kind, name = _kind_name(req.body if isinstance(req.body, dict) else {})
    with bridge.reads():
        return _item(kind, name)


@route("POST", "/api/settings/item/save")
def save_item(req: Request) -> dict:
    import json

    import yaml

    from dockitchen import identity
    body = req.body if isinstance(req.body, dict) else {}
    kind, name = _kind_name(body)
    text, base = body.get("text"), body.get("base_sha")
    if not isinstance(text, str) or not text.strip():
        raise ApiError(400, "The text is empty.")
    if len(text) > ITEM_MAX:
        raise ApiError(400, f"The text is longer than {ITEM_MAX} characters.")
    if not isinstance(base, str) or not re.fullmatch(r"[0-9a-f]{6,64}", base):
        raise ApiError(400, "base_sha is missing: reload the page")
    rec = {"action": f"{kind}_save", "base_sha": base, "by": identity.user()}
    if kind == "reviewer":
        rec.update(reviewer=name, text=text)
    elif kind == "voice":
        rec.update(voice=name, text=text)
    else:
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as e:
            raise ApiError(400, f"The image style is not valid YAML: {str(e).splitlines()[0]}") from None
        if not isinstance(data, dict):
            raise ApiError(400, "The image style must be YAML settings (key: value lines).")
        data.pop("name", None)
        rec.update(style=name, data=data)
    out = bridge.run_cli(["template", "apply-edit", "--record={file:edit.json}", "--store=app"],
                         {"edit.json": json.dumps(rec)})
    events.publish("settings")
    events.publish("templates")
    with bridge.reads():
        now = _item(kind, name)
    return {"kind": kind, "name": name, "text": now["text"], "sha": now["sha"], "path": now["path"], "commit": out.get("commit") or "",
            "pushed": bool(out.get("pushed")), **({"note": out["note"]} if out.get("note") else {})}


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
