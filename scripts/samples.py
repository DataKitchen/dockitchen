"""Run the plugin samples: one working sample of each kind of plugin, with no new accounts (0.6.5, first cut).

    uv run --extra litellm python scripts/samples.py                       # the fake model (what CI runs)
    uv run --extra litellm --extra anthropic python scripts/samples.py --model all
    uv run python scripts/samples.py --demo-blog ~/my-workspace            # copy a workspace, publish one document locally

Every sample runs DocKitchen's own code, as `python -m dockitchen ...` in a child process. Only the last hop to an
outside service points at something on this machine, which this script starts in a temp folder:

- an OpenAI-compatible HTTP stand-in (for the litellm backend: OpenAI, Gemini and every other litellm provider),
- a receiver that saves what it is sent (the webhook destination, and the Slack and webhook notification rules),
- WordPress and Ghost stand-ins that answer from DocKitchen's recorded tapes (the built-in wordpress destination, and
  the dockitchen-ghost plugin, pip-installed from plugins/dockitchen-ghost into a folder in the temp dir),
- a bare git repo (the website destination's site repo, pushed by the publish queue),
- a fake `codex` program on PATH (the codex-cli backend),
- folders (the file, command and local-site destinations).

The samples workspace (`samples/` in the repo) is copied into the temp folder and run there; the original is never
written. Code approvals (`dockitchen trust approve`) and the user config live in that temp folder too, so nothing
here changes your own settings, and nothing in `samples/` approves anything.

`--model` picks the model behind the drafts and the sample step: `fake` (default; no network), `claude-cli` (your
Claude Code sign-in) or `anthropic` (ANTHROPIC_API_KEY, from the environment or the dockitchen keychain entry);
repeat it or say `all`. A real model is for a local run before a release, never CI. No key is printed or written.

Each sample prints one line, `PASS`, `FAIL` or `SKIP`, then a summary. Exit 1 when any failed (or, with `--strict`,
when any was skipped), else 0. `docs/how-to/run-the-plugin-samples.md` says more.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
SAMPLES = REPO / "samples"
MODELS = {"fake": "fake:samples", "claude-cli": "claude-cli:claude-haiku-5-5",
          "anthropic": "anthropic:claude-haiku-5-5"}
LITELLM_MODEL = "litellm:openai/samples-stub"
CODEX_MODEL = "codex-cli:samples-model"
DOC = "hello"
TOPIC = "Keeping a decision log"
DUMMY_OPENAI_KEY = "samples-dummy-key-not-real"     # litellm's OpenAI client wants some key; the stand-in ignores it
# The notification secrets' values: addresses on the local receiver whose paths hold made-up tokens, as a Slack
# incoming webhook's does. A message must never show them.
SLACK_TOKEN = "T0SAMPLES/B0SAMPLES/samplesSlackToken42"  # noqa: S105 (made-up sample token)
HOOK_TOKEN = "samplesHookToken42"  # noqa: S105 (made-up sample token)
TIMEOUT = 900       # seconds for one command; a real model's draft takes well under a minute
# The made-up keys the tape stand-ins expect: the WordPress tapes' application password (user `editor`), and a Ghost
# Admin API key in Ghost's `<id>:<hex secret>` shape. Neither is real.
WP_TAPES = REPO / "tests" / "tapes" / "wordpress"
# S105: made-up tape password
WP_PASSWORD = "abcd efgh ijkl mnop qrst uvwx"  # noqa: S105 gitleaks:allow (the tapes' made-up test password)
GHOST_PACKAGE = REPO / "plugins" / "dockitchen-ghost"
GHOST_TAPES = GHOST_PACKAGE / "src" / "dockitchen_ghost" / "tapes"
GHOST_KEY = "5a3e1e5a3e1e5a3e1e5a3e1e:" + "0123456789abcdef" * 4      # gitleaks:allow (made up)
# The tapes the stand-ins answer from: the good answers (a publish with an image, an update, an unpublish), in order;
# the first entry for a method and path wins, so a tape of a failure is never one of these.
WP_TAPE_NAMES = ("publish_draft_with_image", "update_live", "unpublish_trash")
GHOST_TAPE_NAMES = ("publish", "update", "unpublish")

FAKE_DRAFT = ("<text># Keep a decision log\n\n"
              "Small teams forget why they chose what they chose. A decision log fixes that.\n\n"
              "Write each decision down in one shared file: what was decided, by whom, and why.\n</text>")
FAKE_STEP = "Start the log with the next decision your team makes."
STUB_TEXT = ("<text># A note from the OpenAI-compatible stand-in\n\n"
             "This draft came back from the local stand-in through the litellm backend.\n\n"
             "No key and no account were used.\n</text>")
CODEX_TEXT = ("<text># A note from the fake codex\n\n"
              "This draft came back from a fake codex program on PATH through the codex-cli backend.\n</text>")


# ---- results ----

@dataclass
class Result:
    status: str         # PASS | FAIL | SKIP
    name: str
    detail: str = ""


class Skip(Exception):
    pass


@dataclass
class Report:
    results: list[Result] = field(default_factory=list)
    out: object = None

    def add(self, r: Result) -> None:
        self.results.append(r)
        line = f"{r.status:<4}  {r.name}" + (f": {r.detail}" if r.detail else "")
        print(line, file=self.out or sys.stdout, flush=True)

    def count(self, status: str) -> int:
        return sum(1 for r in self.results if r.status == status)


# ---- the stand-ins ----

class StandIns:
    """One local HTTP server: `POST /v1/chat/completions` answers as OpenAI's API does (and records the request);
    `POST /hooks/<anything>` saves the JSON body it gets, under its path. 127.0.0.1 only."""

    def __init__(self, completion_text: str = STUB_TEXT):
        self.completion_text = completion_text
        self.chat: list[dict] = []
        self.hooks: list[tuple[str, dict]] = []
        stand_ins = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):        # quiet
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                try:
                    data = json.loads(body or b"{}")
                except ValueError:
                    data = {"_raw": body.decode("utf-8", "replace")}
                if self.path.rstrip("/").endswith("/chat/completions"):
                    stand_ins.chat.append(data)
                    answer = {"id": "chatcmpl-samples", "object": "chat.completion", "created": int(time.time()),
                              "model": data.get("model", "samples-stub"),
                              "choices": [{"index": 0, "finish_reason": "stop",
                                           "message": {"role": "assistant", "content": stand_ins.completion_text}}],
                              "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30}}
                    self._send(200, answer)
                elif self.path.startswith("/hooks/"):
                    stand_ins.hooks.append((self.path, data))
                    self._send(200, {"ok": True})
                else:
                    self._send(404, {"error": "not found"})

            def _send(self, status: int, obj: dict) -> None:
                raw = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> StandIns:
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()

    def received(self, prefix: str) -> list[dict]:
        return [body for path, body in self.hooks if path.startswith(prefix)]


class TapeStandIn:
    """A local stand-in for a web service, answering from recorded-HTTP tapes (dockitchen.testing.recorded's format).
    A request gets the answer of the first tape entry with its method and path (the query and body are not matched,
    so any document publishes); the tape's host in an answer becomes the stand-in's address. `auth` checks the
    Authorization header: a request whose header does not pass gets 401. Every request is kept in `seen`."""

    def __init__(self, tapes: list[Path], tape_host: str, auth=None):
        from urllib.parse import urlsplit
        self.routes: dict[tuple[str, str], dict] = {}
        for tape in tapes:
            for e in yaml.safe_load(tape.read_text(encoding="utf-8")) or []:
                req = e["request"]
                self.routes.setdefault((req["method"].upper(), urlsplit(req["url"]).path), e["response"])
        self.tape_host, self.auth = tape_host.rstrip("/"), auth
        self.seen: list[dict] = []
        stand_in = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _do(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                path = urlsplit(self.path).path
                stand_in.seen.append({"method": self.command, "path": self.path, "body": body,
                                      "auth": self.headers.get("Authorization") or ""})
                if stand_in.auth and not stand_in.auth(self.headers.get("Authorization") or ""):
                    return self._send(401, {"message": "the stand-in did not get the expected key"})
                resp = stand_in.routes.get((self.command, path))
                if resp is None:
                    return self._send(404, {"message": f"not on the tape: {self.command} {path}"})
                obj = json.loads(json.dumps(resp.get("json", {})).replace(stand_in.tape_host, stand_in.url))
                self._send(int(resp.get("status", 200)), obj)

            do_GET = do_POST = do_PUT = do_DELETE = _do

            def _send(self, status: int, obj) -> None:
                raw = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> TapeStandIn:
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()


def install_ghost(target: Path, env: dict) -> Path:
    """pip-install plugins/dockitchen-ghost (not editable, as a user gets it) into `target`, a folder the Ghost
    sample's commands put on PYTHONPATH, so the real environment is never changed. Skip when no installer works."""
    if (target / "dockitchen_ghost").is_dir():
        return target
    tries = []
    if shutil.which("uv"):
        tries.append(["uv", "pip", "install", "-q", "--no-deps", "--python", sys.executable, "--target", str(target),
                      str(GHOST_PACKAGE)])
    if importlib.util.find_spec("pip") is not None:
        tries.append([sys.executable, "-m", "pip", "install", "-q", "--no-deps", "--target", str(target),
                      str(GHOST_PACKAGE)])
    if not tries:
        raise Skip("neither uv nor pip is here to install plugins/dockitchen-ghost into the temp folder")
    errors = []
    for cmd in tries:
        p = subprocess.run(cmd, env={k: v for k, v in env.items() if k != "PYTHONPATH"}, capture_output=True,
                           text=True, encoding="utf-8", timeout=TIMEOUT)
        if p.returncode == 0 and (target / "dockitchen_ghost").is_dir():
            return target
        errors.append(f"{cmd[0]}: {tail(p.stdout + p.stderr, 2)}")
    raise Skip("could not install plugins/dockitchen-ghost into the temp folder (it builds with hatchling, which "
               "needs the network the first time): " + "; ".join(errors))


FAKE_CODEX = '''#!{python}
"""A fake `codex` for the samples: answers `codex exec ... --output-last-message FILE -` with a canned draft."""
import sys
from pathlib import Path

args = sys.argv[1:]
if args[:1] == ["--version"]:
    print("codex-samples 0.0 (a fake for the DocKitchen samples)")
    sys.exit(0)
prompt = sys.stdin.read()
Path({log!r}).write_text(prompt, encoding="utf-8")
Path(args[args.index("--output-last-message") + 1]).write_text({text!r}, encoding="utf-8")
'''


# ---- running dockitchen ----

def isolated_env(tmp: Path, extra: dict | None = None) -> dict:
    """The environment for the child processes: this one without any WRITER_* or DOCKITCHEN_* variable (a test suite's
    or a shell's), with the user config, cache and code approvals in `tmp`. HOME stays, so claude finds its sign-in."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("WRITER_", "DOCKITCHEN_"))
           and k not in ("GIT_DIR", "GIT_WORK_TREE", "OPENAI_API_KEY", "OPENAI_API_BASE", "OPENAI_BASE_URL")}
    (tmp / "config").mkdir(parents=True, exist_ok=True)
    env.update({
        "XDG_CONFIG_HOME": str(tmp / "config"),
        "DOCKITCHEN_USER_CONFIG": str(tmp / "config" / "dockitchen" / "config.yaml"),
        "DOCKITCHEN_CACHE": str(tmp / "cache"),
        "DOCKITCHEN_SYNC": "manual",            # never pull or push on its own
        "DOCKITCHEN_USER": "samples",
        "GIT_AUTHOR_NAME": "DocKitchen Samples", "GIT_AUTHOR_EMAIL": "samples@example.com",
        "GIT_COMMITTER_NAME": "DocKitchen Samples", "GIT_COMMITTER_EMAIL": "samples@example.com",
        "GIT_TERMINAL_PROMPT": "0",
        "PYTHONUTF8": "1",
    })
    env.update(extra or {})
    return env


def dk(env: dict, cwd: Path, *argv: str, replies: list[str] | None = None, check: bool = True) -> dict:
    """`python -m dockitchen <argv> --json` in `cwd`: its JSON object (plus `_exit` and `_out`). `replies` are the
    fake model's answers for this command. Raises RuntimeError on a non-zero exit when `check`."""
    if replies is not None:
        Path(env["WRITER_FAKE_RESPONSES"]).write_text(json.dumps(replies), encoding="utf-8")
    p = subprocess.run([sys.executable, "-m", "dockitchen", *argv, "--json"], cwd=cwd, env=env,
                       capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL, timeout=TIMEOUT)
    obj: dict = {}
    for line in reversed(p.stdout.strip().splitlines()):
        try:
            obj = json.loads(line)
            break
        except ValueError:
            continue
    obj = obj if isinstance(obj, dict) else {"value": obj}
    obj["_exit"], obj["_out"] = p.returncode, p.stdout + p.stderr
    if check and p.returncode != 0:
        raise RuntimeError(f"dockitchen {' '.join(argv)} exited {p.returncode}: {tail(obj['_out'])}")
    return obj


def git(cwd: Path, *argv: str, env: dict | None = None) -> str:
    p = subprocess.run(["git", *argv], cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8")
    if p.returncode != 0:
        raise RuntimeError(f"git {' '.join(argv)} exited {p.returncode}: {tail(p.stdout + p.stderr)}")
    return p.stdout


def tail(text: str, n: int = 6) -> str:
    return " | ".join(line.strip() for line in (text or "").strip().splitlines()[-n:])


def run_sample(report: Report, name: str, fn, *args) -> bool:
    try:
        detail = fn(*args)
    except Skip as e:
        report.add(Result("SKIP", name, str(e)))
        return False
    except Exception as e:  # noqa: BLE001 - every failure is a FAIL line, and the next sample still runs
        msg = str(e) if isinstance(e, (RuntimeError, AssertionError)) and str(e) else \
            f"{type(e).__name__}: {e} ({tail(traceback.format_exc(), 2)})"
        report.add(Result("FAIL", name, msg))
        return False
    report.add(Result("PASS", name, detail or ""))
    return True


def need(cond, message: str) -> None:
    if not cond:
        raise AssertionError(message)


# ---- one pass over the samples workspace ----

class Pass:
    """The samples workspace copied into `tmp/<label>/ws`, run with `model` behind its drafts."""

    def __init__(self, label: str, model: str, base: Path, stand_ins: StandIns, wp: TapeStandIn | None = None,
                 ghost: TapeStandIn | None = None):
        self.label, self.model, self.si = label, model, stand_ins
        self.si_wp, self.si_ghost, self.base = wp, ghost, base
        self.tmp = base / label
        self.ws = self.tmp / "ws"
        self.remote = self.tmp / "site-remote.git"
        self.site_out = self.tmp / "site-out"
        self.bin = self.tmp / "bin"
        self.codex_log = self.tmp / "codex-prompt.txt"
        extra = {
            "DOCKITCHEN_WORKSPACE": str(self.ws),
            "DOCKITCHEN_SITE_OUT": str(self.site_out),
            "DOCKITCHEN_PERSON_ASKED": "1",     # the person running the samples asked for these publishes
            "WRITER_FAKE_RESPONSES": str(self.tmp / "responses.json"),
            "WRITER_AUTO_REVIEW": "0",
            "OPENAI_API_BASE": stand_ins.url + "/v1", "OPENAI_BASE_URL": stand_ins.url + "/v1",
            "OPENAI_API_KEY": DUMMY_OPENAI_KEY,
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",      # litellm reads its price list from the package, not the web
            # each pass has its own paths on the receiver, so a pass counts only what it sent
            "SAMPLES_SLACK_HOOK": f"{stand_ins.url}/hooks/{label}/slack/{SLACK_TOKEN}",
            "SAMPLES_WEBHOOK_HOOK": f"{stand_ins.url}/hooks/{label}/notify/{HOOK_TOKEN}",
            "PUBLISH_SAMPLES_WORDPRESS": WP_PASSWORD,
            "PUBLISH_SAMPLES_GHOST": GHOST_KEY,
        }
        self.env = isolated_env(self.tmp, extra)
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env.get("PATH", "")
        if label != "anthropic":
            self.env.pop("ANTHROPIC_API_KEY", None)     # only the anthropic pass may see the key
        self.fake = label == "fake"

    def replies(self, *texts: str) -> list[str] | None:
        return list(texts) if self.fake else None

    def cli(self, *argv: str, replies: list[str] | None = None, check: bool = True) -> dict:
        return dk(self.env, self.ws, *argv, replies=replies, check=check)

    # -- setup

    def setup(self) -> None:
        shutil.copytree(SAMPLES, self.ws)
        self.bin.mkdir(parents=True)
        codex = self.bin / "codex"
        codex.write_text(FAKE_CODEX.format(python=sys.executable, log=str(self.codex_log), text=CODEX_TEXT))
        codex.chmod(0o755)
        cfg = Path(self.env["DOCKITCHEN_USER_CONFIG"])
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(yaml.safe_dump({"models": {"writer": self.model}}))
        # the webhook destination posts to the local receiver: set in the copy only
        dest = self.ws / "destinations" / "webhook.yaml"
        d = yaml.safe_load(dest.read_text())
        d["settings"]["url"] = f"{self.si.url}/hooks/{self.label}/destination"
        dest.write_text(yaml.safe_dump(d, sort_keys=False))
        # the WordPress destination goes to its tape stand-in, with the tapes' made-up application password
        if self.si_wp is not None:
            dest = self.ws / "destinations" / "wordpress.yaml"
            d = yaml.safe_load(dest.read_text())
            d["settings"]["url"] = self.si_wp.url + "/"
            dest.write_text(yaml.safe_dump(d, sort_keys=False))
        git(self.ws, "init", "-q", "-b", "main", env=self.env)
        git(self.ws, "add", "-A", env=self.env)
        git(self.ws, "commit", "-q", "-m", "The plugin samples workspace", env=self.env)
        git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.remote), env=self.env)
        git(self.ws, "remote", "add", "origin", str(self.remote), env=self.env)
        git(self.ws, "push", "-q", "-u", "origin", "main", env=self.env)
        # approve the workspace's code, in this temp folder's own approvals file (never yours, never samples/)
        self.cli("trust", "approve", "plugins/sample-step/plugin.yaml", "plugins/sample-step/step.py",
                 "plugins/sample-image-maker/plugin.yaml", "plugins/sample-image-maker/maker.py",
                 "--destination", "command", "--yes")

    # -- helpers

    def current(self, doc: str = DOC) -> str:
        return (self.ws / "docs" / doc / "current.md").read_text(encoding="utf-8")

    def draft(self, doc: str, model: str | None, replies: list[str] | None, topic: str = TOPIC) -> dict:
        self.cli("new", doc, "--template", "sample", "--input", f"topic={topic}")
        argv = ["add", doc, "draft", "--body", "Draft it."] + (["--model", model] if model else [])
        step = self.cli(*argv)["step"]
        return self.cli("run", doc, step, "--no-review", "--no-steps", replies=replies)

    def call_md(self, doc: str) -> str:
        found = sorted((self.ws / "docs" / doc / "build").glob("*/runs/*/**/call*.md"))
        return "\n".join(p.read_text(encoding="utf-8") for p in found)

    def publish(self, dest: str) -> dict:
        res = self.cli("publish", DOC, "--to", dest)
        rec = res.get("record") or {}
        need(rec.get("status") == "done", f"publish to {dest} did not finish: {tail(res['_out'])}")
        return rec

    # -- the samples

    def backend_model(self) -> str:
        if self.label == "anthropic":
            have = subprocess.run([sys.executable, "-c", "from dockitchen import keys; import sys; "
                                   "sys.exit(0 if keys.get('ANTHROPIC_API_KEY') else 1)"], env=self.env).returncode
            if have != 0:
                raise Skip("no ANTHROPIC_API_KEY in the environment or the dockitchen keychain entry")
            if importlib.util.find_spec("anthropic") is None:
                raise Skip("the anthropic package is not installed (uv run --extra anthropic ...)")
        if self.label == "claude-cli" and shutil.which("claude") is None:
            raise Skip("claude (Claude Code) is not on PATH")
        self.draft(DOC, None, self.replies(FAKE_DRAFT))
        text = self.current()
        need(text.count("<!-- p:") >= 1 and "# " in text, f"the draft has no title or paragraph: {text[:200]!r}")
        backend = self.model.split(":", 1)[0]
        need(f"backend {backend}" in self.call_md(DOC), f"call.md does not name backend {backend}")
        title = next((line[2:] for line in text.splitlines() if line.startswith("# ")), "?")
        return f"drafted {DOC!r} with {self.model} ({title!r})"

    def backend_litellm(self) -> str:
        if importlib.util.find_spec("litellm") is None:
            raise Skip("the litellm package is not installed (uv run --extra litellm ...)")
        before = len(self.si.chat)
        self.draft("via-litellm", LITELLM_MODEL, None, topic="The litellm backend")
        need(len(self.si.chat) > before, "the OpenAI-compatible stand-in got no request")
        need("litellm backend" in self.current("via-litellm"), "the draft is not the stand-in's answer")
        need(self.si.chat[-1].get("model") == "samples-stub", f"model sent: {self.si.chat[-1].get('model')!r}")
        return f"{LITELLM_MODEL} -> the stand-in at {self.si.url}/v1 answered the draft; no key"

    def backend_codex(self) -> str:
        self.draft("via-codex", CODEX_MODEL, None, topic="The codex backend")
        need("fake codex" in self.current("via-codex"), "the draft is not the fake codex's answer")
        need("The codex backend" in self.codex_log.read_text(encoding="utf-8"), "codex was not sent the brief")
        return f"{CODEX_MODEL} -> the fake codex on PATH answered the draft"

    def step_plugin(self) -> str:
        step = self.cli("add", DOC, "plugin", "--plugin", "sample-step")["step"]
        self.cli("run", DOC, step, replies=self.replies(FAKE_STEP))
        text = self.current()
        need("Closing line: " in text, "the step's closing line is not in the document")
        line = text.split("Closing line: ", 1)[1].strip().splitlines()[0]
        return f"workspace manifest plugins/sample-step, one model call through the engine ({line[:60]!r})"

    def image_maker(self) -> str:
        step = self.cli("make-image", DOC, "--target", "p1", "--body", "A grey placeholder for the decision log")["step"]
        self.cli("run", DOC, step)
        pics = sorted((self.ws / "docs" / DOC / "images" / "out").glob(f"{DOC}-*.png"))
        need(pics, "no images/out/<doc>-<sha>.png")
        need(pics[-1].read_bytes()[:8] == b"\x89PNG\r\n\x1a\n", "the picture is not a PNG")
        need(f"images/out/{pics[-1].name}" in self.current(), "the document does not show the picture")
        return f"placeholder PNG at docs/{DOC}/images/out/{pics[-1].name}, placed after p1"

    def dest_file(self) -> str:
        rec = self.publish("file")
        out = self.ws / rec["path"]
        need(out.is_file() and out.stat().st_size > 0, f"{rec['path']} is missing or empty")
        return f"wrote {rec['path']}"

    def dest_html(self) -> str:
        rec = self.publish("html")
        text = (self.ws / rec["path"]).read_text(encoding="utf-8")
        need("<h1>" in text and "<p>" in text and "<!--" not in text, f"{rec['path']} is not the converted HTML")
        return f"wrote {rec['path']} through the Markdown to HTML converter"

    def dest_linkedin(self) -> str:
        rec = self.publish("linkedin")
        code = ("import json, os; from dockitchen.app import bridge; from dockitchen.app.api.publish import info; "
                "from dockitchen.app.routes import Request; bridge.set_root(os.environ['DOCKITCHEN_WORKSPACE']); "
                f"r = info(Request(method='GET', path='/api/docs/{DOC}/publish', params={{'doc': '{DOC}'}}, "
                "query={}, body=None, server=None)); "
                "print(json.dumps(next(d for d in r['destinations'] if d['name'] == 'linkedin').get('preview')))")
        p = subprocess.run([sys.executable, "-c", code], cwd=self.ws, env=self.env, capture_output=True, text=True,
                           encoding="utf-8", timeout=TIMEOUT)
        need(p.returncode == 0, f"the Publish box failed: {tail(p.stderr)}")
        pv = json.loads(p.stdout.strip().splitlines()[-1])
        need(pv and pv["chars"] > 0 and pv["text"] and "<!--" not in pv["text"] and "#" not in pv["text"],
             f"no LinkedIn preview in the Publish box: {pv!r}")
        return f"the Publish box's preview: {pv['chars']} characters, see more: {pv['see_more']}; wrote {rec['path']}"

    def dest_local_site(self) -> str:
        rec = self.publish("my-site")
        page = self.ws / rec["path"]
        built = self.site_out / "posts" / DOC / "index.html"
        need(page.is_file(), f"{rec['path']} is missing")
        need(built.is_file() and "<html" in built.read_text(encoding="utf-8").lower(), f"{built} was not built")
        return f"wrote {rec['path']} and built {built.relative_to(self.tmp).as_posix()}"

    def dest_webhook(self) -> str:
        before = len(self.si.received(f"/hooks/{self.label}/destination"))
        self.publish("webhook")
        got = self.si.received(f"/hooks/{self.label}/destination")
        need(len(got) > before, "the receiver got nothing")
        body = got[-1]
        need(set(body) >= {"slug", "title", "markdown", "html"} and body["slug"] == DOC,
             f"the body is not {{slug, title, markdown, html}}: {sorted(body)}")
        saved = self.tmp / "webhook-body.json"
        saved.write_text(json.dumps(body, indent=2))
        return f"the local receiver got {{slug, title, markdown, html}} (saved {saved.relative_to(self.tmp).as_posix()})"

    def dest_command(self) -> str:
        rec = self.publish("command")
        out = self.ws / "out" / "command" / f"{DOC}.md"
        need(out.is_file() and out.stat().st_size > 0, "scripts/save_to_folder.py wrote nothing")
        need(rec.get("exit") in (0, None), f"exit {rec.get('exit')}")
        return f"scripts/save_to_folder.py wrote out/command/{DOC}.md"

    def dest_website(self) -> str:
        git(self.ws, "add", "-A", env=self.env)
        git(self.ws, "commit", "-q", "-m", "The samples so far", env=self.env)
        git(self.ws, "push", "-q", env=self.env)
        self.cli("publish-queue", "request", DOC, "website", "--by", "samples")
        res = self.cli("publish", "--pending")
        need(res["_exit"] == 0, f"publish --pending: {tail(res['_out'])}")
        page = git(self.tmp, "--git-dir", str(self.remote), "show", f"main:site/pages/{DOC}.md", env=self.env)
        need(page.startswith("---\n") and f"doc: {DOC}" in page, "the pushed page has no front matter")
        sha = git(self.tmp, "--git-dir", str(self.remote), "rev-parse", "--short", "main", env=self.env).strip()
        return f"the publish queue committed site/pages/{DOC}.md and pushed it to the bare repo (main at {sha})"

    def dest_wordpress(self) -> str:
        if self.si_wp is None:
            raise Skip("no WordPress stand-in in this run")
        before = len(self.si_wp.seen)
        rec = self.publish("wordpress")
        seen = self.si_wp.seen[before:]
        posts = [r for r in seen if r["method"] == "POST" and r["path"].endswith("/wp/v2/posts")]
        need(posts, f"the WordPress stand-in got no post: {[(r['method'], r['path']) for r in seen]}")
        sent = json.loads(posts[-1]["body"])
        need(sent.get("status") == "draft" and sent.get("content"), f"the post is not a draft with content: {sent}")
        need(rec.get("service") == "WordPress" and "action=edit" in (rec.get("draft_url") or ""),
             f"the result has no WordPress post: {rec}")
        entry = self._service_entry("WordPress")
        need(WP_PASSWORD not in json.dumps([rec, entry]), "a record holds the application password")
        media = [r for r in seen if r["path"].endswith("/wp/v2/media")]
        return (f"a draft post {entry['id']} on the WordPress stand-in (tests/tapes/wordpress), "
                f"{len(media)} image(s) uploaded; its editor link in published.json")

    def _service_entry(self, service: str) -> dict:
        """published.json's record of the document's post in `service` (a destination built on the base)."""
        pub = json.loads((self.ws / "docs" / DOC / "published.json").read_text(encoding="utf-8"))
        found = [e for e in pub.values() if isinstance(e, dict) and e.get("kind") == "service"
                 and e.get("service") == service and e.get("id")]
        need(found, f"published.json keeps no {service} post: {sorted(pub)}")
        return found[-1]

    def dest_ghost(self) -> str:
        if self.si_ghost is None:
            raise Skip("no Ghost stand-in in this run (dockitchen-ghost not tried)")
        site = install_ghost(self.base / "ghost-site", self.env)
        env = {**self.env, "PYTHONPATH": str(site) + os.pathsep + self.env.get("PYTHONPATH", "")}
        p = subprocess.run([sys.executable, "-m", "dockitchen", "plugins", "--json"], cwd=self.ws, env=env,
                           capture_output=True, text=True, encoding="utf-8", timeout=TIMEOUT)
        try:
            listed = json.loads(p.stdout).get("plugins", [])
        except ValueError:
            listed = []
        need(any(x.get("name") == "ghost" and x.get("kind") == "destination" and x.get("allowed") for x in listed),
             f"dockitchen plugins does not list the installed ghost destination: {tail(p.stdout + p.stderr)}")
        dest = self.ws / "destinations" / "ghost.yaml"         # in the copy only: samples/ has no Ghost
        dest.write_text(yaml.safe_dump({"name": "ghost", "label": "Ghost (local stand-in)", "runs": "local",
                                        "how": "ghost", "settings": {"url": self.si_ghost.url,
                                                                     "secret": "PUBLISH_SAMPLES_GHOST"}},
                                       sort_keys=False))
        tpl = self.ws / "templates" / "sample" / "template.yaml"
        t = yaml.safe_load(tpl.read_text())
        t["destinations"] = [*t["destinations"], "ghost"]
        tpl.write_text(yaml.safe_dump(t, sort_keys=False))
        before = len(self.si_ghost.seen)
        res = dk(env, self.ws, "publish", DOC, "--to", "ghost")
        rec = res.get("record") or {}
        need(rec.get("status") == "done", f"publish to ghost did not finish: {tail(res['_out'])}")
        seen = self.si_ghost.seen[before:]
        posts = [r for r in seen if r["method"] == "POST" and "/ghost/api/admin/posts/" in r["path"]]
        need(posts, f"the Ghost stand-in got no post: {[(r['method'], r['path']) for r in seen]}")
        need(posts[-1]["auth"].startswith("Ghost ") and GHOST_KEY.split(":")[1] not in posts[-1]["auth"],
             "the post was not sent with a Ghost token")
        need(rec.get("service") == "Ghost" and rec.get("draft") is True, f"no Ghost draft: {rec}")
        entry = self._service_entry("Ghost")
        need(not any(part in json.dumps([rec, entry]) for part in GHOST_KEY.split(":")),
             "a record holds part of the key")
        return f"the pip-installed dockitchen-ghost made draft {entry['id']} on the Ghost stand-in (its own tapes)"

    def _no_secret(self, bodies: list[dict]) -> None:
        raw = json.dumps(bodies)
        for bad in (self.si.url, SLACK_TOKEN, HOOK_TOKEN, "samplesSlackToken42", "/hooks/"):
            need(bad not in raw, f"a message holds {bad!r}")

    def notify_slack(self) -> str:
        got = self.si.received(f"/hooks/{self.label}/slack/")
        need(got, "the Slack rule sent nothing")
        need(all(set(b) == {"text"} for b in got), f"a Slack body is not {{text}}: {got[0]}")
        self._no_secret(got)
        return f"{len(got)} messages of {{text}}, no URL or token in them (first: {got[0]['text'][:70]!r})"

    def notify_webhook(self) -> str:
        got = self.si.received(f"/hooks/{self.label}/notify/")
        need(got, "the webhook rule sent nothing")
        need(all(b.get("event") in ("publish", "publish_failed") and b.get("doc") for b in got),
             f"a webhook body has no event or doc: {got[0]}")
        need(not [b for b in got if b.get("event") == "publish_failed"], "a publish failed")
        self._no_secret(got)
        return f"{len(got)} publish events, no URL or token in them"

    def notify_server_alert(self) -> str:
        """A server's alert rules (its config's `notify:`) through the code its executor sends them with. No server
        runs: the rules are read with notify.rules_from and a job_failed alert is sent with notify.send_to."""
        before = len(self.si.hooks)
        code = ("from dockitchen import notify; "
                "rules = notify.rules_from([{'on': ['job_failed'], 'kind': 'slack', 'secret': 'SAMPLES_SLACK_HOOK'}, "
                "{'on': ['job_failed'], 'kind': 'webhook', 'secret': 'SAMPLES_WEBHOOK_HOOK'}], 'samples server config'); "
                "text = 'DocKitchen (samples): the draft of hello (asked by Samples) failed: ' + notify.scrub_error("
                "'push to https://user:hunter2@git.example.com/x.git failed'); "
                "fails = notify.send_to(rules, 'job_failed', {'event': 'job_failed', 'text': text}); "
                "raise SystemExit(1 if fails else 0)")
        p = subprocess.run([sys.executable, "-c", code], cwd=self.ws, env=self.env, capture_output=True, text=True,
                           encoding="utf-8", timeout=60)
        need(p.returncode == 0, f"send_to failed: {tail(p.stdout + p.stderr)}")
        got = [b for _, b in self.si.hooks[before:]]
        need(len(got) == 2, f"expected 2 alerts, got {len(got)}")
        self._no_secret(got)
        need("hunter2" not in json.dumps(got), "the alert holds the password from the error")
        return "a job_failed alert reached the Slack and webhook rules; no URL, token or password in it"


def run_pass(report: Report, label: str, base: Path, si: StandIns, once: bool, wp: TapeStandIn | None = None,
             ghost: TapeStandIn | None = None) -> None:
    p = Pass(label, MODELS[label], base, si, wp, ghost)
    tag = f"[{label}]"
    if not run_sample(report, f"{tag} setup: samples workspace, bare repo, approvals", p.setup):
        return
    if not run_sample(report, f"{tag} backend {label}", p.backend_model):
        report.add(Result("SKIP", f"{tag} the other samples", "they build on the draft above"))
        return
    if once:
        run_sample(report, f"{tag} backend litellm (OpenAI-compatible stand-in)", p.backend_litellm)
        run_sample(report, f"{tag} backend codex-cli (fake codex on PATH)", p.backend_codex)
    run_sample(report, f"{tag} step plugin sample-step", p.step_plugin)
    run_sample(report, f"{tag} image maker sample-image-maker", p.image_maker)
    run_sample(report, f"{tag} destination file", p.dest_file)
    run_sample(report, f"{tag} destination file as HTML (markdown_html)", p.dest_html)
    run_sample(report, f"{tag} destination preview linkedin", p.dest_linkedin)
    run_sample(report, f"{tag} destination local-site", p.dest_local_site)
    run_sample(report, f"{tag} destination webhook (local receiver)", p.dest_webhook)
    run_sample(report, f"{tag} destination command (script to a folder)", p.dest_command)
    run_sample(report, f"{tag} destination website (publish queue, bare git repo)", p.dest_website)
    run_sample(report, f"{tag} destination wordpress (tape stand-in)", p.dest_wordpress)
    run_sample(report, f"{tag} destination ghost plugin, pip-installed (tape stand-in)", p.dest_ghost)
    run_sample(report, f"{tag} notification slack rule", p.notify_slack)
    run_sample(report, f"{tag} notification webhook rule", p.notify_webhook)
    if once:
        run_sample(report, f"{tag} notification server alert rules (send_to)", p.notify_server_alert)


# ---- the demo blog ----

def tree_state(root: Path) -> dict:
    """What must not change in a source workspace: HEAD, every ref (remote-tracking ones too), the remotes and
    `git status`."""
    def g(*argv):
        p = subprocess.run(["git", *argv], cwd=root, capture_output=True, text=True, encoding="utf-8")
        return p.stdout
    return {"head": g("rev-parse", "HEAD"), "refs": g("for-each-ref"), "remotes": g("remote", "-v"),
            "status": g("status", "--porcelain", "--untracked-files=all")}


def _publish_demo(env: dict, ws: Path, tmp: Path, name: str) -> str | None:
    """Publish `name` to the copy's local site; what it did, or None when the publish did not go through."""
    res = dk(env, ws, "publish", name, "--to", "samples-local-site", check=False)
    rec = res.get("record") or {}
    if res["_exit"] != 0 or rec.get("status") != "done":
        return None
    page = ws / rec["path"]
    built = tmp / "site-out" / "posts" / Path(rec["path"]).stem / "index.html"
    need(page.is_file(), f"{rec['path']} is missing")
    need(built.is_file(), f"{built} was not built")
    return f"published {name!r} to {rec['path']} and built {built.relative_to(tmp).as_posix()}"


def demo_blog(report: Report, source: Path, base: Path, doc: str | None = None) -> None:
    """Copy the workspace at `source` into `base/demo-blog/ws` (its files, not its `.git` or its symlinks; the copy
    gets a fresh git with no remotes), and publish one of its documents to a local site there. Reads `source` only;
    checks afterwards that it is unchanged."""
    source = source.expanduser().resolve()
    tmp = base / "demo-blog"
    ws = tmp / "ws"
    state: dict = {}

    def setup() -> str:
        need((source / "dockitchen.workspace.yaml").is_file(), f"{source} has no dockitchen.workspace.yaml")
        need(not tmp.resolve().is_relative_to(source), "the temp folder is inside the workspace")
        state["before"] = tree_state(source)
        remotes = [r for r in git(source, "remote").split() if r]       # read only
        # Never a `.git` as it is: a worktree's or a submodule's is a file pointing at the real repo, whose remotes a
        # `git remote remove` in the copy would delete. Never a symlink as it is either: a linked docs/ or
        # destinations/ would be written through. The copy holds the files themselves, and a git of its own.
        shutil.copytree(source, ws, symlinks=False, ignore_dangling_symlinks=True,
                        ignore=shutil.ignore_patterns(".git"))     # a nested repo's (a submodule's) too
        need(not any(p.is_symlink() for p in ws.rglob("*")), "the copy still holds a symlink")
        ident = {**os.environ, "GIT_AUTHOR_NAME": "DocKitchen samples", "GIT_AUTHOR_EMAIL": "samples@example.invalid",
                 "GIT_COMMITTER_NAME": "DocKitchen samples", "GIT_COMMITTER_EMAIL": "samples@example.invalid"}
        git(ws, "init", "-q", "-b", "main", env=ident)
        git(ws, "add", "-A", env=ident)
        git(ws, "commit", "-q", "--no-verify", "--allow-empty", "-m", f"A copy of {source.name}", env=ident)
        need(git(ws, "rev-parse", "--git-common-dir").strip() == ".git", "the copy's git is not its own")
        need(not git(ws, "remote").strip(), "the copy has a remote")
        return (f"copied to {ws} with a git of its own (no remotes; the source's were "
                f"{', '.join(remotes) or 'none'})")

    def publish() -> str:
        env = isolated_env(tmp, {"DOCKITCHEN_WORKSPACE": str(ws), "DOCKITCHEN_SITE_OUT": str(tmp / "site-out"),
                                 "DOCKITCHEN_PERSON_ASKED": "1",
                                 "DOCKITCHEN_NOTIFY": "off",        # its notify rules go nowhere
                                 "DOCKITCHEN_TRUST": "refuse",      # and none of its own code runs
                                 "WRITER_FAKE_RESPONSES": str(tmp / "responses.json"),
                                 "WRITER_REQUIRE_TEMPLATE": "0"})   # the replay below makes a document with none
        cfg = Path(env["DOCKITCHEN_USER_CONFIG"])
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(yaml.safe_dump({"models": {"writer": "fake:demo-blog"}}))
        settings = yaml.safe_load((ws / "dockitchen.workspace.yaml").read_text(encoding="utf-8")) or {}
        dests = ws / str(settings.get("destinations") or "destinations")
        dests.mkdir(parents=True, exist_ok=True)
        (dests / "samples-local-site.yaml").write_text(yaml.safe_dump(
            {"name": "samples-local-site", "label": "Local site (the samples)", "runs": "local", "how": "local-site"}))
        (ws / "site").mkdir(exist_ok=True)
        docs_dir = ws / str(settings.get("docs") or "docs")
        docs = dk(env, ws, "docs")["documents"]
        names = [doc] if doc else [d["name"] for d in docs if d.get("main")]
        need(names, "no document with a draft to publish")
        tried = []
        for name in names:
            src = docs_dir / name
            current = (src / "current.md").read_text(encoding="utf-8") if (src / "current.md").is_file() else ""
            out = _publish_demo(env, ws, tmp, name)     # a failed publish may rebuild current.md: read it first
            if out:
                return out
            # A workspace built on a server keeps its runs there (build/ is not committed), so its documents cannot
            # publish from a clone. Replay the document as a new one in the copy: its pictures, and its current text
            # as the fake model's draft. It has no template and a plain voice of the samples' own, so none of the
            # workspace's own code (a voice's checks, a template's steps) runs.
            if not current.strip():
                tried.append(f"{name}: no current.md")
                continue
            new = f"{name}-samples"
            voice = ws / str(settings.get("personas") or "personas") / "writers" / "samples-plain"
            voice.mkdir(parents=True, exist_ok=True)
            (voice / "SKILL.md").write_text("# Plain\n\nThe samples' voice: no checks.\n", encoding="utf-8")
            made = dk(env, ws, "new", new, "--voice", "writers/samples-plain", check=False)
            if made["_exit"] != 0:
                tried.append(f"{name}: new failed: {made.get('error') or tail(made['_out'], 2)}")
                continue
            if (src / "images").is_dir():
                shutil.copytree(src / "images", docs_dir / new / "images", dirs_exist_ok=True)
            text = "\n".join(line for line in current.splitlines()
                             if not (line.startswith("<!--") and line.endswith("-->")))
            step = dk(env, ws, "add", new, "draft", "--body", "Replay the published text.")["step"]
            dk(env, ws, "run", new, step, "--no-review", "--no-steps", replies=[f"<text>{text.strip()}\n</text>"])
            out = _publish_demo(env, ws, tmp, new)
            if out:
                return out + f" (replayed from {name!r}: its runs are not in the repo)"
            tried.append(f"{name}: the replayed copy did not publish")
        raise AssertionError("no document published: " + "; ".join(tried))

    def unchanged() -> str:
        need("before" in state, "the setup did not run")
        after = tree_state(source)
        for key in ("head", "refs", "remotes", "status"):
            need(after[key] == state["before"][key], f"the source workspace's {key} changed")
        return f"{source}: HEAD, refs, remotes and git status are as they were; nothing was pushed"

    if run_sample(report, "[demo-blog] copy the workspace, with a git of its own", setup):
        run_sample(report, "[demo-blog] publish one document to a local site", publish)
    run_sample(report, "[demo-blog] the source workspace is unchanged", unchanged)


# ---- main ----

def run(models: list[str], demo: Path | None = None, doc: str | None = None, keep: bool = False,
        out=None) -> Report:
    report = Report(out=out)
    base = Path(tempfile.mkdtemp(prefix="dockitchen-samples-"))
    try:
        wp_auth = "Basic " + base64.b64encode(f"editor:{WP_PASSWORD}".encode()).decode()
        with StandIns() as si, \
                TapeStandIn([WP_TAPES / f"{t}.yaml" for t in WP_TAPE_NAMES], "https://blog.example.com", auth=wp_auth.__eq__) as wp, \
                TapeStandIn([GHOST_TAPES / f"{t}.yaml" for t in GHOST_TAPE_NAMES], "https://ghost.example.com",
                            auth=lambda h: h.startswith("Ghost ")) as ghost:
            print(f"stand-ins at {si.url}; temp folder {base}", file=out or sys.stdout, flush=True)
            for i, label in enumerate(models):
                run_pass(report, label, base, si, once=i == 0, wp=wp, ghost=ghost)
            if demo is not None:
                demo_blog(report, demo, base, doc)
    finally:
        if keep:
            print(f"kept {base}", file=out or sys.stdout)
        else:
            shutil.rmtree(base, ignore_errors=True)
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", action="append", choices=[*MODELS, "all"],
                    help="the model behind the drafts: fake (default), claude-cli, anthropic or all; repeatable")
    ap.add_argument("--demo-blog", type=Path, metavar="PATH",
                    help="also copy the workspace at PATH to a temp folder and publish one document to a local site")
    ap.add_argument("--doc", help="with --demo-blog: the document to publish (default: the first that publishes)")
    ap.add_argument("--no-samples", action="store_true", help="with --demo-blog: run only the demo blog")
    ap.add_argument("--strict", action="store_true", help="a skipped sample fails the run (CI)")
    ap.add_argument("--keep", action="store_true", help="keep the temp folder and print where it is")
    args = ap.parse_args(argv)
    chosen = args.model or ["fake"]
    models = list(MODELS) if "all" in chosen else list(dict.fromkeys(chosen))
    if args.no_samples:
        models = []
    with contextlib.suppress(AttributeError):
        sys.stdout.reconfigure(line_buffering=True)
    report = run(models, args.demo_blog, args.doc, args.keep)
    passed, failed, skipped = report.count("PASS"), report.count("FAIL"), report.count("SKIP")
    print(f"\n{passed} passed, {failed} failed, {skipped} skipped")
    return 1 if failed or (args.strict and skipped) else 0


if __name__ == "__main__":
    sys.exit(main())
