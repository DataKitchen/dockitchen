"""The tools of `dockitchen mcp` (Step 2.4, Design calls 4 and 5): each wraps one or more CLI commands.

A tool's arguments are data. They are checked against its input schema before anything runs: a document, template,
step, version, comment id, target or reviewer is an identifier that must match its pattern (none can start with
`-`); an option's value is passed as one `--opt=value` argument. Free text a person or model writes (an instruction,
review points, a comment body, template inputs) goes to the command through a file, never through argv. A text that
still travels as an option value (a note, a quote, a publish setting, a branch version's instruction) may not hold
`{step}` or `{file:...}`, the placeholders a job substitutes in its calls.

Every tool runs the CLI in a child process, never in this one (the `--json` capture is per process, and a command
may exit the interpreter):
- a step-making tool starts a background job (`jobs.start`) and returns its id at once: poll `job_status`, read
  `job_result`. `branch`, `loop` and `replay` start a job only with `yes: true`; with `yes: false` they return the
  plan (what would run, how many model calls) at once.
- the others run synchronously (at most `TIMEOUT` seconds) as `python -m dockitchen.mcp_tools`, which reads the
  command's argv as JSON on stdin and runs `dockitchen --json <argv>`: free text in an option value never shows in
  the process list either. Each is its own outermost command (auto-sync and notifications as when a person runs it).

`call` answers an MCP tool result: the command's JSON object as text and as `structuredContent`, `isError` when it
holds `error`.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import yaml

from dockitchen import images_store, jobs, portable
from dockitchen.engine.ids import STEP_RE
from dockitchen.engine.templates_lib import check_schema

SETTING_MAX = 4000  # characters in one publish setting's value
TIMEOUT = 600       # seconds a synchronous tool may run
STATE = ".dockitchen/mcp"   # under the workspace root: a sync tool's files while it runs (ignores itself)

# Design call 5's patterns
DOC = r"^[a-z0-9][a-z0-9-]*$"
STEP = rf"^(?:{STEP_RE.replace(chr(92) + 'd', '[0-9]')}|seed)$"     # ASCII digits only (\d is any Unicode digit)
VERSION = r"^[a-z0-9][a-z0-9-]{0,39}$"
COMMENT = r"^c[0-9]{8}-[0-9]{6}-[a-z0-9]{1,16}(-[0-9]+)?$"
NAME = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"          # a reviewer, a person
JOB = r"^j[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$"
KEY = r"^[a-z][a-z0-9_]{0,63}$"
ELEMENT = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$"     # an element id such as p3 (comments.TARGET_RE)
DATE = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
UNTIL = r"^[A-Za-z0-9_][A-Za-z0-9_<>=.:]{0,63}$"     # ai_score<0.3, score>=8:rubric, no_high_points
THEN = r"^(?:review|none|loop:[A-Za-z0-9_<>=.:]{1,64})$"
HTTPS = r"^https://[^\s\x00-\x1f\x7f]+$"         # an image's URL: https, one line (add-image checks the host)
URL_MAX = 2048
ALT_MAX = 1000              # characters in an image's description (as the app's Add image)
CAPTION_MAX = 2000
DATA_RAW_MAX = (images_store.MAX_IMAGE_BYTES // 3 + 1) * 4 + 4    # base64 characters of the largest image
DATA_MAX = DATA_RAW_MAX + DATA_RAW_MAX // 32 + 256      # slack for line breaks and a `data:<type>;base64,` prefix
_DATA_URL = re.compile(r"\Adata:[A-Za-z0-9.+/-]{0,100}(?:;[A-Za-z0-9._+-]{1,64}=[^;,]{0,200}){0,8};base64,", re.I)
_B64_SPACE = re.compile(r"[ \t\r\n\f\v]+")


class ArgError(Exception):
    """An argument the tool refuses: one line naming the field."""


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict
    calls: Callable[[dict], list[list[str]]]
    job: bool                   # starts a background job (with a `yes` argument: only when it is true)
    read_only: bool
    files: Callable[[dict], dict[str, str]] | None = None     # free text: file name -> text, `{file:<name>}` in calls
    in_files: tuple[str, ...] = ()      # the arguments whose text goes to `files` (may hold any characters)


# --- schemas ---

def _s(pattern: str, description: str) -> dict:
    return {"type": "string", "pattern": pattern, "description": description}


def _text(description: str, max_length: int = 100_000) -> dict:
    return {"type": "string", "minLength": 1, "maxLength": max_length, "description": description}


def _bool(description: str) -> dict:
    return {"type": "boolean", "description": description}


def _obj(properties: dict, required: tuple[str, ...] = ()) -> dict:
    out = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        out["required"] = list(required)
    return out


A_DOC = _s(DOC, "the document's name (lowercase letters, digits, dashes)")
A_STEP = _s(STEP, "a step id such as s001 or s202612121530-ab12, or seed")
A_YES = _bool("false: only show the plan (what would run, how many model calls); true: run it as a background job")


# --- calls ---

def _opt(name: str, value) -> list[str]:
    """`--name=value`, or nothing when the value is absent."""
    return [] if value is None else [f"--{name}={value}"]


def _flag(name: str, on) -> list[str]:
    return [f"--{name}"] if on else []


def _names(values) -> str | None:
    return ",".join(values) if values else None


def _then_run(doc: str) -> list[str]:
    return ["run", doc, "{step}"]


def _new(a: dict) -> list[list[str]]:
    return [["new", a["doc"], f"--template={a['template']}",
             *(["--inputs-file={file:inputs.yaml}"] if a.get("inputs") else [])]]


def _new_files(a: dict) -> dict[str, str]:
    if not a.get("inputs"):
        return {}
    return {"inputs.yaml": yaml.safe_dump(a["inputs"], allow_unicode=True, sort_keys=False)}


def _branch(a: dict) -> list[list[str]]:
    names = [v["name"] for v in a.get("versions") or []]
    if len(set(names)) != len(names):
        raise ArgError("arguments.versions: each version needs its own name")
    versions = ["--versions-file={file:versions.yaml}"] if names else []
    return [["branch", a["doc"], a["step"], *versions, *_opt("then", a.get("then")), *_opt("pick", a.get("pick")),
             *_flag("resume", a.get("resume")), *_flag("yes", a["yes"])]]


def _branch_files(a: dict) -> dict[str, str]:
    """The versions' instructions (free text) as `--versions-file`'s YAML mapping: name -> instruction."""
    versions = {v["name"]: v["instruction"] for v in a.get("versions") or []}
    return {"versions.yaml": yaml.safe_dump(versions, allow_unicode=True, sort_keys=False)} if versions else {}


def _loop(a: dict) -> list[list[str]]:
    return [["loop", a["doc"], a["step"], f"--until={a['until']}", *_opt("max-rounds", a.get("max_rounds")),
             *_opt("panel", _names(a.get("panel"))), *_flag("yes", a["yes"])]]


def _request(a: dict) -> list[list[str]]:
    settings = a.get("settings") or {}
    for k, v in settings.items():
        if not re.search(KEY.replace("$", r"\Z"), k) or not isinstance(v, str):
            raise ArgError(f"arguments.settings.{k}: needs a key of lowercase letters, digits and _, and a text value")
        if len(v) > SETTING_MAX:
            raise ArgError(f"arguments.settings.{k}: at most {SETTING_MAX} characters")
    sets = [f"--set={k}={v}" for k, v in settings.items()]
    return [["publish-queue", "request", a["doc"], *([a["target"]] if a.get("target") else []),
             *_opt("step", a.get("step")), *sets]]


def _comment_add(a: dict) -> list[list[str]]:
    assign = [f"--assign={n}" for n in a.get("assign") or []]
    return [["comment", "add", a["doc"], "--body-file={file:body.md}", *_opt("step", a.get("step")),
             *_opt("target", a.get("target")), *_opt("quote", a.get("quote")), *_flag("request", a.get("request")),
             *assign, *_opt("due", a.get("due"))]]


def _comment_list(a: dict) -> list[list[str]]:
    return [["comment", "list", *([a["doc"]] if a.get("doc") else []), *_flag("all", a.get("all")),
             *_flag("resolved", a.get("resolved")), *_opt("assigned-to", a.get("assigned_to")),
             *_flag("requests", a.get("requests"))]]


def _add_image(a: dict) -> list[list[str]]:
    if ("url" in a) == ("data" in a):
        raise ArgError("arguments: give the image as url or data, not both and not neither")
    source = "--file={file:image.bin}" if "data" in a else f"--url={a['url']}"
    return [["add-image", a["doc"], f"--target={a['target']}", source, "--alt-file={file:alt.txt}",
             *(["--caption-file={file:caption.txt}"] if a.get("caption") else []), *_opt("where", a.get("where")),
             *_opt("after", a.get("step"))]]


def _add_image_files(a: dict) -> dict[str, str | bytes]:
    """The description and caption (free text), and the image's decoded bytes, checked before anything is written."""
    files: dict[str, str | bytes] = {"alt.txt": a["alt"]}
    if a.get("caption"):
        files["caption.txt"] = a["caption"]
    if "data" in a:
        text = _B64_SPACE.sub("", _DATA_URL.sub("", a["data"].strip(), count=1))
        try:
            data = base64.b64decode(text, validate=True)
        except (binascii.Error, ValueError):
            raise ArgError("arguments.data: not base64: give the image file's bytes as base64 (line breaks and a "
                           "data:image/...;base64, prefix are fine)") from None
        if len(data) > images_store.MAX_IMAGE_BYTES:
            raise ArgError(f"arguments.data: the image is larger than {images_store._mb(images_store.MAX_IMAGE_BYTES)}")
        if images_store.sniff_type(data) is None:
            raise ArgError("arguments.data: not a PNG, JPEG, WebP or GIF")
        files["image.bin"] = data
    return files


def _make_image(a: dict) -> list[list[str]]:
    return [["make-image", a["doc"], f"--target={a['target']}", *_opt("where", a.get("where")),
             *_opt("after", a.get("step")), "--body-file={file:description.md}"], _then_run(a["doc"])]


A_TARGET = _s(ELEMENT, "where the image goes: a paragraph id such as p3 (the image goes after it) or an image or "
              "placeholder id such as img:hero (the image replaces it)")
A_WHERE = {"type": "string", "enum": ["after", "replace"],
           "description": "after the target, or in its place (default: replace an image, after a paragraph)"}
A_SHOWN = _s(STEP, "the draft (step id) you looked at: refused, changing nothing, when it is no longer the current one")


def _body(key: str, name: str = "body.md") -> Callable[[dict], dict[str, str]]:
    return lambda a: {name: a[key]}


_TOOLS = [
    Tool("workspace", "The workspace: its root, documents folder, version and settings.", _obj({}),
         lambda a: [["workspace"]], job=False, read_only=True),
    Tool("list_documents", "Every document: its template, main and current step, published targets, claim.",
         _obj({}), lambda a: [["docs"]], job=False, read_only=True),
    Tool("status", "A document's steps, which are stale, and which is current.", _obj({"doc": A_DOC}, ("doc",)),
         lambda a: [["status", a["doc"]]], job=False, read_only=True),
    Tool("list_templates", "The templates a new document can start from.", _obj({}),
         lambda a: [["template", "list"]], job=False, read_only=True),
    Tool("show_template", "A template's inputs, steps and review panel.",
         _obj({"template": _s(DOC, "the template's name")}, ("template",)),
         lambda a: [["template", "show", a["template"]]], job=False, read_only=True),
    Tool("diff", "The change a step made (against the step before it), or the difference between two steps.",
         _obj({"doc": A_DOC, "a": A_STEP, "b": _s(STEP, "a second step (optional)")}, ("doc", "a")),
         lambda a: [["diff", a["doc"], a["a"], *([a["b"]] if a.get("b") else [])]], job=False, read_only=True),
    Tool("review_points", "A review step's numbered points: for each, who made it, its number, severity, its text "
         "and whether the meta-reviewer picked it. Read these to choose what apply_points applies.",
         _obj({"doc": A_DOC, "step": _s(STEP, "a review step's id (from status, or the review job's result)")},
              ("doc", "step")),
         lambda a: [["review-points", a["doc"], a["step"]]], job=False, read_only=True),
    Tool("new_document", "Start a new document from a template, with the template's inputs.",
         _obj({"doc": A_DOC, "template": _s(DOC, "the template's name (list_templates)"),
               "inputs": {"type": "object", "description": "the template's inputs: key -> value (show_template)",
                          "additionalProperties": True}}, ("doc", "template")),
         _new, job=False, read_only=False, files=_new_files, in_files=("inputs",)),
    Tool("draft", "Draft the whole document from an instruction: adds a draft step and runs it as a background job "
         "(returns a job id; poll job_status, then read job_result).",
         _obj({"doc": A_DOC, "instruction": _text("what to write")}, ("doc", "instruction")),
         lambda a: [["add", a["doc"], "draft", "--scope=document", "--body-file={file:body.md}"], _then_run(a["doc"])],
         job=True, read_only=False, files=_body("instruction"), in_files=("instruction",)),
    Tool("run_step", "Run (or re-run) one step as a background job.",
         _obj({"doc": A_DOC, "step": A_STEP, "no_review": _bool("after a document draft, skip the review round")},
              ("doc", "step")),
         lambda a: [["run", a["doc"], a["step"], *_flag("no-review", a.get("no_review"))]], job=True,
         read_only=False),
    Tool("review", "Have the review panel read the whole document: adds a review step and runs it as a background "
         "job.",
         _obj({"doc": A_DOC, "after": _s(STEP, "the step to review (default: the current one)"),
               "reviewers": {"type": "array", "items": _s(NAME, "a reviewer's name"),
                             "description": "the reviewers (default: the document's panel)"}}, ("doc",)),
         lambda a: [["add", a["doc"], "review", "--scope=document", *_opt("after", a.get("after")),
                     *_opt("reviewers", _names(a.get("reviewers")))], _then_run(a["doc"])],
         job=True, read_only=False),
    Tool("apply_points", "Apply chosen review points: adds an apply-review step from a review step and runs it as a "
         "background job (returns a job id; poll job_status, then read job_result). Get the points from "
         "review_points: pass the text of each point you chose, one per line.",
         _obj({"doc": A_DOC, "review_step": _s(STEP, "the review step the points come from (review_points' step)"),
               "points": _text("the chosen points' text, one point per line (the `text` of review_points' points)")}, ("doc", "review_step", "points")),
         lambda a: [["add", a["doc"], "apply-review", f"--from-review={a['review_step']}",
                     "--body-file={file:points.md}"], _then_run(a["doc"])],
         job=True, read_only=False, files=_body("points", "points.md"), in_files=("points",)),
    Tool("branch", "Try versions from a step (each from its own instruction), then review or loop them and pick one. "
         "yes: false shows the plan; yes: true runs it as a background job.",
         _obj({"doc": A_DOC, "step": A_STEP,
               "versions": {"type": "array", "description": "the versions to try",
                            "items": _obj({"name": _s(VERSION, "the version's name"),
                                           "instruction": _text("what this version does differently", 4000)},
                                          ("name", "instruction"))},
               "then": _s(THEN, "review (default), none, or loop:<until>[:<rounds>]"),
               "pick": {"type": "string", "enum": ["human", "judge"], "description": "who picks the version"},
               "resume": _bool("finish a branch from this step that stopped"), "yes": A_YES},
              ("doc", "step", "yes")),
         _branch, job=True, read_only=False, files=_branch_files, in_files=("versions",)),
    Tool("loop", "Review and revise from a step until a condition holds. yes: false shows the plan; yes: true runs "
         "it as a background job.",
         _obj({"doc": A_DOC, "step": A_STEP, "until": _s(UNTIL, "ai_score<X, score>=N[:rubric] or no_high_points"),
               "max_rounds": {"type": "integer", "minimum": 1, "maximum": 20, "description": "at most this many"},
               "panel": {"type": "array", "items": _s(NAME, "a reviewer's name"),
                         "description": "the reviewers (default: the document's panel)"}, "yes": A_YES},
              ("doc", "step", "until", "yes")),
         _loop, job=True, read_only=False),
    Tool("replay", "Re-run a step and everything after it. yes: false shows the plan; yes: true runs it as a "
         "background job.",
         _obj({"doc": A_DOC, "step": A_STEP, "stale_only": _bool("only the stale steps"), "yes": A_YES},
              ("doc", "step", "yes")),
         lambda a: [["replay", a["doc"], a["step"], *_flag("stale-only", a.get("stale_only")),
                     *_flag("yes", a["yes"])]], job=True, read_only=False),
    Tool("pick_version", "Make a step or a named version the document's current one.",
         _obj({"doc": A_DOC, "version": _s(VERSION, "a step id or a version's name")}, ("doc", "version")),
         lambda a: [["checkout", a["doc"], a["version"]]], job=False, read_only=False),
    Tool("add_image", "Put an image you have into the document at the target: give its bytes (data, base64) or an "
         "https url. Like the app's Add image: no model call; the image is stored under images/out/ and an edit step "
         "puts it in the current draft at once (answers its step, path and image). PNG, JPEG, WebP or GIF up to 10 MB; "
         "SVG is refused.",
         _obj({"doc": A_DOC, "target": A_TARGET, "alt": _text("what the image shows (its alt text)", ALT_MAX),
               "caption": _text("a caption under the image", CAPTION_MAX), "where": A_WHERE, "step": A_SHOWN,
               "url": {"type": "string", "pattern": HTTPS, "maxLength": URL_MAX,
                       "description": "a public https address of the image (give url or data)"},
               "data": {"type": "string", "minLength": 1, "maxLength": DATA_MAX,
                        "description": "the image file's bytes, base64 (give url or data; a data: URL prefix and "
                                       "line breaks are fine). For a big picture, url is the practical route"},
               "filename": {"type": "string", "maxLength": 255,
                            "description": "the file's name (optional, ignored: the type is sniffed from the bytes)"}},
              ("doc", "target", "alt")),
         _add_image, job=False, read_only=False, files=_add_image_files, in_files=("alt", "caption", "data", "filename")),
    Tool("make_image", "Have the document's image maker draw an image from a description and put it in the document "
         "at the target, as the app's Make image does: adds the maker's step and runs it as a background job (returns "
         "a job id; poll job_status, then read job_result). The maker is the template's image_maker, else the "
         "company-wide defaults.image_maker; status names it (image_maker), and a document with none is refused. One "
         "run may make up to the maker's max_calls model calls: say so and ask first.",
         _obj({"doc": A_DOC, "target": A_TARGET, "description": _text("what the image should show", 4000),
               "where": A_WHERE, "step": A_SHOWN}, ("doc", "target", "description")),
         _make_image, job=True, read_only=False, files=_body("description", "description.md"),
         in_files=("description",)),
    Tool("remove_image", "Take an image (or a Missing image placeholder) out of the document, as the app's Remove image "
         "does: an edit step with no model call, at once (answers its step, path and removed). A text paragraph is "
         "refused. The image's file stays under images/.",
         _obj({"doc": A_DOC, "target": _s(ELEMENT, "the image's id: a paragraph id such as p3 or img:hero"),
               "step": A_SHOWN}, ("doc", "target")),
         lambda a: [["remove-image", a["doc"], f"--target={a['target']}", *_opt("after", a.get("step"))]],
         job=False, read_only=False),
    Tool("request_publish", "Ask for a publish: the request is pinned to a step and processed by the publish "
         "server.",
         _obj({"doc": A_DOC, "target": _s(DOC, "the destination (default: the template's)"),
               "step": _s(STEP, "the step to publish (default: main's)"),
               "settings": {"type": "object", "description": "settings such as slug, description, tags (key -> "
                            "text)", "additionalProperties": {"type": "string", "maxLength": SETTING_MAX}}}, ("doc",)),
         _request, job=False, read_only=False),
    Tool("comment_add", "Comment on a document (or a request: someone is asked to act).",
         _obj({"doc": A_DOC, "body": _text("the comment"), "step": _s(STEP, "the step it is about"),
               "target": _s(ELEMENT, "the element it is about, such as p3"),
               "quote": {"type": "string", "maxLength": 500, "description": "the words it is about"},
               "request": _bool("a request: needs assign"),
               "assign": {"type": "array", "items": _s(NAME, "a person"), "description": "who the request is for"},
               "due": _s(DATE, "when a request is due (YYYY-MM-DD)")}, ("doc", "body")),
         _comment_add, job=False, read_only=False, files=_body("body"), in_files=("body",)),
    Tool("comment_list", "List comments: open ones by default.",
         _obj({"doc": _s(DOC, "one document (default: every one)"), "all": _bool("open and resolved"),
               "resolved": _bool("resolved only"), "assigned_to": _s(NAME, "only requests for this person"),
               "requests": _bool("only requests")}),
         _comment_list, job=False, read_only=True),
    Tool("comment_reply", "Reply to a comment.",
         _obj({"doc": A_DOC, "id": _s(COMMENT, "the comment's id"), "body": _text("the reply")},
              ("doc", "id", "body")),
         lambda a: [["comment", "reply", a["doc"], a["id"], "--body-file={file:body.md}"]], job=False,
         read_only=False, files=_body("body"), in_files=("body",)),
    Tool("comment_resolve", "Mark a comment resolved.",
         _obj({"doc": A_DOC, "id": _s(COMMENT, "the comment's id"),
               "note": {"type": "string", "maxLength": 2000, "description": "how it was resolved"}}, ("doc", "id")),
         lambda a: [["comment", "resolve", a["doc"], a["id"], *_opt("note", a.get("note"))]], job=False,
         read_only=False),
    Tool("claim", "Claim a document: tell others you are working on it.",
         _obj({"doc": A_DOC, "note": {"type": "string", "maxLength": 500, "description": "what you are doing"},
               "hours": {"type": "integer", "minimum": 1, "maximum": 720, "description": "how long (default 24)"},
               "force": _bool("take over someone else's claim")}, ("doc",)),
         lambda a: [["claim", a["doc"], *_opt("note", a.get("note")), *_opt("hours", a.get("hours")),
                     *_flag("force", a.get("force"))]], job=False, read_only=False),
    Tool("unclaim", "Remove a claim on a document.",
         _obj({"doc": A_DOC, "force": _bool("remove someone else's claim")}, ("doc",)),
         lambda a: [["unclaim", a["doc"], *_flag("force", a.get("force"))]], job=False, read_only=False),
    Tool("claims", "Every claim in the workspace.", _obj({}), lambda a: [["claims"]], job=False, read_only=True),
    Tool("job_status", "A background job's status (running, done, failed or lost) and its last log lines.",
         _obj({"job": _s(JOB, "the job's id")}, ("job",)),
         lambda a: [["job", "status", a["job"]]], job=False, read_only=True),
    Tool("job_result", "A finished job's result: the JSON object of its last command (its step, path, lines).",
         _obj({"job": _s(JOB, "the job's id")}, ("job",)),
         lambda a: [["job", "result", a["job"]]], job=False, read_only=True),
]

TOOLS: dict[str, Tool] = {t.name: t for t in _TOOLS}
WAIT_FOR_JOBS = ("pick_version", "new_document", "add_image", "remove_image")    # sync tools that would change what a running job works on


def listing() -> list[dict]:
    """`tools/list`'s entries."""
    return [{"name": t.name, "description": t.description, "inputSchema": t.input_schema,
             "annotations": {"readOnlyHint": t.read_only}} for t in _TOOLS]


# --- checking ---

def _strings(value, path: str):
    """Every string in `value` with where it is."""
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(v, f"{path}.{k}")
            yield f"{path} key", k
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _strings(v, f"{path}[{i}]")


def check(tool: Tool, arguments) -> None:
    """Raise ArgError unless the arguments fit the tool's schema and travel safely."""
    if not isinstance(arguments, dict):
        raise ArgError("arguments: must be an object")
    errs = check_schema(arguments, tool.input_schema, "arguments")
    if errs:
        raise ArgError("; ".join(errs))
    for where, text in _strings(arguments, "arguments"):
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            raise ArgError(f"{where}: not valid Unicode text (a lone surrogate)") from None
    for key, value in arguments.items():
        if key in tool.in_files:
            continue
        for where, text in _strings(value, f"arguments.{key}"):
            if "\x00" in text:
                raise ArgError(f"{where}: may not hold a NUL character")
            if jobs._SUB.search(text) or "{file:" in text:
                raise ArgError(f"{where}: may not hold {{step}} or {{file:...}}")


def _error(message: str) -> dict:
    return {"error": message, "code": 2}


def result(obj: dict) -> dict:
    """An MCP tool result for a command's JSON object."""
    return {"content": [{"type": "text", "text": json.dumps(obj, ensure_ascii=False)}], "structuredContent": obj,
            "isError": "error" in obj}


# --- running ---

def _env(root: Path, requester=None) -> dict:
    from dockitchen.backends import default_backend_name, env as backend_env
    env = backend_env.worker_env(default_backend_name(), requester, root, extra=backend_env.tuning())
    env.pop("DOCKITCHEN_PROGRESS", None)
    if portable.WINDOWS:
        env["PYTHONUTF8"] = "1"     # no re-run of the CLI with its argv (portable.utf8_rerun)
    return portable.dockitchen_env(env)


def _object(stdout: str, code: int) -> dict:
    for text in (stdout, *reversed(stdout.splitlines())):
        try:
            obj = json.loads(text)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
        if isinstance(obj, list):       # a native command that prints an array (`template list`): MCP needs an object
            return {"result": obj}
    return _error(f"the command printed no JSON object (exit {code})")


def _state_dir(root: Path) -> Path:
    d = root / STATE
    d.mkdir(parents=True, exist_ok=True)
    ignore = d / ".gitignore"
    if not ignore.is_file():
        ignore.write_text("*\n", encoding="utf-8")
    return d


def _substitute(argv: list[str], folder: Path | None) -> list[str]:
    def one(m: re.Match) -> str:
        if folder is None or m.group(0) == "{step}" or not (folder / m.group(1)).is_file():
            raise ArgError(f"internal: {m.group(0)} cannot be resolved")
        return str((folder / m.group(1)).resolve())
    return [jobs._SUB.sub(one, a) for a in argv]


def run_sync(argv: list[str], root: Path, files: dict[str, str | bytes], requester=None) -> dict:
    """Run `dockitchen --json <argv>` in a child process (argv on its stdin); its JSON object. `files` are text, or
    bytes (the app's image upload), in a folder only this user can read, removed when the command ends."""
    folder = None
    try:
        if files:
            folder = _state_dir(root) / secrets.token_hex(8)
            folder.mkdir(mode=0o700)
            for name, text in files.items():
                data = text if isinstance(text, bytes) else text.encode("utf-8")
                fd = os.open(folder / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
        argv = _substitute(argv, folder)
        proc = portable.popen_group(portable.dockitchen_cmd(module="dockitchen.mcp_tools", fn="_stdin_main"), cwd=root, env=_env(root, requester),
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=None)
        try:
            out, _ = proc.communicate(json.dumps(["--json", *argv]).encode("utf-8"), timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            portable.kill_group(proc)
            proc.communicate()
            return _error(f"dockitchen {argv[0]} did not finish within {TIMEOUT} s and was stopped")
        return _object(out.decode("utf-8", errors="replace"), proc.returncode)
    finally:
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)


def call(name: str, arguments: dict, root: Path, requester=None, submit: jobs.Submit | None = None,
         instance: str | None = None, backend: str = "") -> dict:
    """Run tool `name` with `arguments` in the workspace at `root`: an MCP tool result. With `instance` (the server),
    the result's object names it. With `submit` (the server's executor), a job tool is not started here but handed
    to `submit` as a `jobs.JobRequest` for `backend`, asked by `requester`, which must then be set: without it the
    call is refused (fail closed). Whatever `submit` raises (the server's busy and budget answers) goes to the caller,
    so this module never imports a server module (C15)."""
    out = _call(name, arguments, root, requester, submit, backend)
    if instance is not None:
        out = result({**out["structuredContent"], "instance": instance})
    return out


def _call(name: str, arguments: dict, root: Path, requester, submit, backend: str) -> dict:
    tool = TOOLS[name]
    arguments = {} if arguments is None else arguments
    try:
        check(tool, arguments)
        calls = tool.calls(arguments)
        files = tool.files(arguments) if tool.files else {}
    except ArgError as e:
        return result(_error(str(e)))
    root = Path(root)
    doc = arguments.get("doc")
    if name in WAIT_FOR_JOBS and doc and (root / jobs.DIR).is_dir():
        live = jobs._live_on(root / jobs.DIR, doc)
        if live:
            return result(_error(f"job {live} is still running on {doc}: wait until job_status says it is done, "
                                 f"then {name} again"))
    if tool.job and arguments.get("yes", True):
        if submit is not None:
            if requester is None:
                return result(_error("internal: a job needs the account that asks for it"))
            req = jobs.JobRequest(tool=name, doc=doc, calls=calls, files=files, requester=requester, backend=backend,
                                  estimate_calls=jobs.estimate_calls(name, arguments, root))
            return result({**submit(req), "next": "poll job_status until it is done or failed, then read job_result"})
        try:
            started = jobs.start(root, name, arguments.get("doc"), calls, files, requester=requester)
        except jobs.JobError as e:
            return result(_error(str(e)))
        return result({**started, "next": "poll job_status until it is done or failed, then read job_result"})
    obj: dict = {}
    for argv in calls:
        try:
            obj = run_sync(argv, root, files, requester)
        except (ArgError, OSError) as e:
            return result(_error(str(e)))
        if "error" in obj:
            break
    return result(obj)


def _stdin_main() -> int:
    """`python -m dockitchen.mcp_tools`: run `dockitchen <argv>`, argv read as a JSON list from stdin."""
    argv = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
        print("error: stdin must hold a JSON list of strings", file=sys.stderr)
        return 2
    from dockitchen.cli import main
    return main(argv)


if __name__ == "__main__":
    sys.exit(_stdin_main())
