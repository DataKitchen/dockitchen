"""Who may publish live, and the record of an agent's publish.

Agents can publish live (0.6.5, a deliberate reversal of 0.6.2's gate). An agent's publish (MCP's `request_publish`,
`dockitchen publish` with no terminal, a request file an agent queued, a server job) goes up as its settings say, with
no second yes, and may ask for `draft: false`; an agent may take a live post down. An explicit `draft: true` from
anyone still makes a draft, except an agent's over a live post, which would take it off the site: that is refused
(`draft_over_live`), since an agent takes a live post down with unpublish, recorded as one. A person at a terminal
(`at_terminal()`, 0.7) is asked again before a live publish or a live takedown, and `--yes` (YES_ENV) answers for a
script; a no is Refused (DECLINED). Every publish or
unpublish an agent makes records who did it (`agent()`): the agent (`mcp` for a server's MCP, `cli-agent` for the
command line with no terminal, `queued-request` for a queued request that does not say, `server-job` for any other job
a server runs), the person it acted for (the signed-in user on a server; the git or user identity on a laptop) and the
step. The record goes into the published.json entry (`agent:
{name, for, step}`; an unpublish's mark carries it too), the Publish box history ("by <person> via agent") and, on a
server, the audit log (`publish_live_by_agent`, `unpublish_live_by_agent`).

The off switch: `publish: agents_live: false` in the server config (the server hands it to its workers as `ENV_LIVE`)
or in the workspace file brings back 0.6.2's gate, exactly as it was. The default is on. When both say, the stricter
wins: false beats true (`agents_live`). The workspace file is read fresh each time, and one that does not load
counts as false.

0.6.2's gate (only when `agents_live()` is false). A publish that no person asked for makes a draft only; publishing
live, and taking a live post down, need a person.

Who is a person:

- the web app's Publish box and Unpublish (a signed-in browser session): the server's executor gives those jobs
  `ENV` (and only those: a job MCP asked for never has it, whatever the server's own environment holds);
- a yes at the terminal's prompt (`person`): only when standard input and standard error are both a terminal, and
  never inside a server or a job it runs;
- a queued request (`publish-queue request`) that a person made records `asked_by_person: true`, and the queue
  publishes it live when it runs.

Everything else is an agent: MCP's `request_publish`, `dockitchen publish` with no terminal, a request file an agent
queued. For an agent, with the switch off, a publish:

- asking for a live one (`draft: false` in the request) is refused (`LIVE_REFUSED`);
- to a destination that cannot hold a draft (`can_draft`) is refused (`no_drafts`);
- over a post that is live on that destination is refused (`live_post`): a draft would take it down or change it;
  so is one whose page is already there and live (`live_page`), such as a version's page under the slug it names;
- otherwise goes up with `draft: true`, which the website destinations write into the page's front matter (the site
  leaves it out) and published.json records, with `DRAFT_NOTE` in the result.

An unpublish of a live post by an agent is refused (`UNPUBLISH_REFUSED`); a draft an agent made it may take down.
On a server, a refusal of an MCP request is written to the audit log (`publish_refused`, `unpublish_refused`).

The gate is enforced for MCP and for the jobs a server runs. On a laptop or in CI it is not: an agent running commands
in a person's own shell acts as that person, and can set `ENV`, write `asked_by_person`, or fake a terminal.

The backstop is the publish step itself (engine/cli._publish_step): whatever path reached it, with the switch off a
publish with no person behind it is a draft, so a request that slips past an earlier check still never goes live.
"""
from __future__ import annotations

import ast
import os
import sys
from pathlib import Path

ENV = "DOCKITCHEN_PERSON_ASKED"     # "1": a person asked for this publish or unpublish (the app's button)
PERSON_TOOLS = ("publish", "unpublish")     # the jobs the app's button starts with ENV set
ENV_LIVE = "DOCKITCHEN_AGENTS_LIVE"     # "0": the server config's `publish: agents_live: false` (its workers get it)
AGENT_ENV = "DOCKITCHEN_AGENT"          # the agent a job or a queued request's publish runs for ("mcp", ...)
AGENT_FOR_ENV = "DOCKITCHEN_AGENT_FOR"  # the person that agent acted for

APP = "from the Publish box in the web app"
LIVE_REFUSED = (f"An agent cannot publish live: a person must publish it {APP}, or run dockitchen publish in a "
                "terminal and answer the prompt. Ask for a draft instead (leave draft out).")
UNPUBLISH_REFUSED = (f"An agent cannot take a live post down: a person must unpublish it {APP}, or run dockitchen "
                     "unpublish in a terminal and answer the prompt.")
DRAFT_NOTE = f"Published as a draft: only a person can publish it live, {APP}."


def no_drafts(label: str) -> str:
    return (f"{label} cannot hold a draft, so an agent cannot publish to it: a person must publish it {APP}, or run "
            f"dockitchen publish in a terminal and answer the prompt.")


def live_post(label: str) -> str:
    return (f"This document is live on {label}, and an agent cannot change a live post: a person must publish it "
            f"{APP}, or run dockitchen publish in a terminal and answer the prompt.")


# ---- may agents publish live (0.6.5)

def agents_live() -> bool:
    """May an agent publish live and take a live post down? True unless the server config (`ENV_LIVE`) or the
    workspace file says `publish: agents_live: false`: the stricter of the two wins. The workspace file is read fresh
    each time (a long-running server never sees a stale switch through workspace._load's cache), and a workspace file
    that does not load turns the switch off: a broken file never reads as on."""
    if flag(os.environ.get(ENV_LIVE)) is False:
        return False
    from dockitchen import workspace
    try:
        root = workspace.workspace_root()
    except workspace.WorkspaceError:    # outside any workspace: only the server's word counts
        return True
    try:
        import yaml
        data = yaml.safe_load((root / workspace.FILE).read_text(encoding="utf-8"))
        if data is None:
            data = {}
        if not isinstance(data, dict):
            return False
        publish = workspace._publish(data)
        workspace.settings(root)        # the rest of the file loads too
    except Exception:  # noqa: BLE001 - a workspace file that does not load (or cannot be read): agents may not go live
        return False
    return publish.get("agents_live") is not False


def agent() -> dict | None:
    """The agent behind this publish or unpublish, {name, for}, or None when a person is (the app's button, a
    person's queued request, or a terminal: the person typed the command, and is asked before anything goes live)."""
    if person_asked():
        return None
    name = (os.environ.get(AGENT_ENV) or "").strip()
    if not name:
        if can_prompt():
            return None
        name = "server-job" if os.environ.get("DOCKITCHEN_SERVER_JOB") == "1" else "cli-agent"
    who = (os.environ.get(AGENT_FOR_ENV) or "").strip()
    if not who:
        from dockitchen import sitepush
        who = sitepush.requester_name()
    return {"name": name, "for": who}


def agent_record(step: str | None = None) -> dict:
    """The published.json fields of an agent's publish: {"agent": {name, for, step}}, or {} for a person's."""
    a = agent()
    return {"agent": {**a, **({"step": step} if step else {})}} if a else {}


def agent_env(a: dict | None) -> dict[str, str]:
    """What a child process that publishes for agent `a` ({name, for}) gets, so its record names them."""
    if not a:
        return {}
    return {AGENT_ENV: str(a.get("name") or "cli-agent"), **({AGENT_FOR_ENV: str(a["for"])} if a.get("for") else {})}


# ---- who asked

def person_asked() -> bool:
    """Did a person ask for this (the app's button gave the job ENV)?"""
    return os.environ.get(ENV) == "1"


def can_prompt() -> bool:
    """Is there a terminal to ask a person on? Never in a server or a job it runs (their terminal is whoever started
    the server, not who asked), never when standard input or standard error is not a terminal (an agent's pipe)."""
    if os.environ.get("DOCKITCHEN_SERVER") == "1" or os.environ.get("DOCKITCHEN_SERVER_JOB") == "1":
        return False
    try:
        return bool(sys.stdin and sys.stdin.isatty() and sys.stderr and sys.stderr.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def ask(question: str) -> bool:
    """Ask on the terminal; only y or yes is a yes."""
    try:
        sys.stderr.write(f"{question} [y/N] ")
        sys.stderr.flush()
        answer = sys.stdin.readline()
    except (OSError, ValueError, EOFError):
        return False
    return answer.strip().lower() in ("y", "yes")


YES_ENV = "DOCKITCHEN_YES"       # "1": `--yes` on publish or unpublish answers the terminal's question (0.7)
DECLINED = "Not published: you answered no."
DECLINED_TAKEDOWN = "Not taken down: you answered no."


def at_terminal() -> bool:
    """A person at a terminal (0.7, decision A): no app button behind this, no agent named, and a terminal to ask on.
    Then a live publish or a live takedown asks again, even with `agents_live`."""
    return not person_asked() and not (os.environ.get(AGENT_ENV) or "").strip() and can_prompt()


def confirm(question: str) -> bool:
    """The terminal's yes to `question`, or `--yes` (YES_ENV) given for a script."""
    return os.environ.get(YES_ENV) == "1" or ask(question)


def person(question: str) -> bool:
    """A person asked: the app's button (ENV), or a yes at the terminal's prompt. False for everything else."""
    return person_asked() or (can_prompt() and ask(question))


def person_env() -> dict[str, str]:
    """What a command a person confirmed gives the child processes that publish for it."""
    return {ENV: "1"}


# ---- what a draft is

_YES, _NO = {"true", "yes", "1"}, {"false", "no", "0"}


def flag(value) -> bool | None:
    """`draft` as a request or a destination says it: True, False, or None (not said, or not a yes or no)."""
    if isinstance(value, bool):
        return value
    s = str(value).strip().lower() if value is not None else ""
    return True if s in _YES else False if s in _NO else None


def asks_live(settings: dict | None) -> bool:
    """Does the request itself ask for a live publish (`draft: false`)?"""
    return flag((settings or {}).get("draft")) is False


def is_draft(settings: dict | None) -> bool:
    return flag((settings or {}).get("draft")) is True


def as_draft(settings: dict) -> dict:
    return {**settings, "draft": "true"}


def effective_draft(publisher: str, settings: dict | None, dest=None) -> bool:
    """Will this publish make a draft? The settings' own `draft` when they say yes or no; otherwise the destination's
    default: a ServiceDestination (Ghost, WordPress) makes a draft unless told `draft: false`, one that holds no drafts
    (a webhook) never does, and the rest (the website destinations, a `publishers:` function) publish live. `dest` is
    the loaded destination when the caller has it; otherwise only a built-in or installed one is asked (a class
    trusted by install): a workspace's own publisher file is never loaded or run to ask."""
    settings = settings or {}
    said = flag(settings.get("draft"))
    if said is not None:
        return said
    if dest is None:
        dest = _trusted_destination(publisher)
    fn = getattr(dest, "is_draft", None)
    if callable(fn):
        try:
            return fn(dict(settings)) is True
        except Exception:  # noqa: BLE001 - a destination that cannot say: judge by the settings alone
            return False
    return False


def with_default(publisher: str, settings: dict | None, dest=None) -> dict:
    """`settings` with `draft: "true"` when this publish makes a draft by its destination's default
    (`effective_draft`) and the settings do not say; else the settings as they are. For the gate's questions and
    checks (`check`, the audit row's `draft`): what the destination will really do."""
    settings = dict(settings or {})
    if flag(settings.get("draft")) is None and effective_draft(publisher, settings, dest):
        return as_draft(settings)
    return settings


def _trusted_destination(publisher: str):
    """The destination object of a built-in or installed destination named `publisher`, or None (a `publishers:` map
    entry that no built-in shadows, a `plugins:` manifest's file, or none at all: those are workspace code)."""
    try:
        from dockitchen import publishers
        from dockitchen.plugins import registry
        from dockitchen.workspace import current
        s = current()
        if s is not None and publisher in dict(s.publishers) and not publishers._builtin(publisher):
            return None
        obj = registry.find("destination", publisher).obj
    except Exception:  # noqa: BLE001 - a destination that cannot be found has no default to give
        return None
    if isinstance(obj, dict):
        return None
    try:
        return obj() if isinstance(obj, type) else obj
    except Exception:  # noqa: BLE001
        return None


def can_draft(publisher: str) -> bool:
    """Can destination `publisher` hold a draft (it reads `draft: true` and keeps the post off the live site)? The
    bundled `website` and `local-site` can; `file`, `command` and `webhook` cannot. A workspace's or pack's publisher
    says it can with `DRAFTS = True` in its file (a `publishers:` function's module, read as text, never run), `drafts:
    true` in its plugin manifest, or a `drafts = True` attribute on an installed destination. Anything that cannot be
    judged cannot."""
    from dockitchen.publishers import map_entry
    try:
        path = map_entry(publisher)          # a map entry named like a built-in is never used (decision B)
        if path is not None:
            return _declares_drafts(path)
        from dockitchen.plugins import registry
        obj = registry.find("destination", publisher).obj
        if isinstance(obj, dict):
            return obj.get("drafts") is True
        return getattr(obj, "drafts", False) is True
    except Exception:  # noqa: BLE001 - a destination that cannot be judged cannot hold a draft
        return False


def _declares_drafts(path: Path) -> bool:
    """`DRAFTS = True` at the top level of a publisher file, read as text."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return False
    for n in tree.body:
        targets = n.targets if isinstance(n, ast.Assign) else [n.target] if isinstance(n, ast.AnnAssign) else []
        value = getattr(n, "value", None)
        if any(isinstance(t, ast.Name) and t.id == "DRAFTS" for t in targets) and isinstance(value, ast.Constant) \
                and value.value is True:
            return True
    return False


def live_record(doc: str, key: str) -> dict | None:
    """The published.json entry `key` of `doc` when it is a live post (not unpublished, not a draft), else None."""
    from dockitchen.unpublish import _read, is_live
    rec = _read(doc).get(key)
    if isinstance(rec, dict) and is_live(rec) and rec.get("draft") is not True:
        return rec
    return None


def live_page(publisher: str, document, settings: dict) -> str | None:
    """The page this publish would write, when it is already there and live (a bundled or installed destination that
    says where it writes: `live_page`); else None. This catches a page another version made live under the slug a
    publish names, which published.json's key for this publish does not show. A workspace's own publisher file is
    never run to ask."""
    from dockitchen.publishers import map_entry
    try:
        if map_entry(publisher) is not None:     # a map entry named like a built-in is never used (decision B)
            return None
        from dockitchen.plugins import registry
        obj = registry.find("destination", publisher).obj
    except Exception:  # noqa: BLE001 - a destination that cannot be found writes nothing
        return None
    fn = getattr(obj, "live_page", None)
    return fn(document, settings) if callable(fn) else None


def record_key(publisher: str, target: str, settings: dict) -> str:
    """The published.json key a publish with these (resolved) settings records (engine/cli._publish_step)."""
    from dockitchen.unpublish import site_key
    base = target if publisher == "command" else site_key(publisher, settings)
    return base + (f"@{settings['head']}" if settings.get("head") else "")


def _over_live(doc: str, target: str, publisher: str, resolved: dict, document=None) -> bool:
    """Would this publish change something live: this document's live post there, or a live page in its place?"""
    return (live_record(doc, record_key(publisher, target, resolved)) is not None
            or live_page(publisher, document, resolved) is not None)


def draft_over_live(label: str) -> str:
    return (f"This document is live on {label}, and a draft would take it off the site: use unpublish to take a live "
            "post down.")


def agent_problem(doc: str, target: str, label: str, publisher: str, asked: dict | None, resolved: dict,
                  document=None) -> str | None:
    """Why an agent may not make this publish (`asked`: the request's own settings; `resolved`: with the
    destination's and the template's; `document`: the text it publishes, when known), or None: it goes up as a
    draft."""
    if asks_live(asked):
        return LIVE_REFUSED
    if not can_draft(publisher):
        return no_drafts(label)
    if _over_live(doc, target, publisher, resolved, document):
        return live_post(label)
    return None


class Refused(Exception):
    """An agent asked for a publish it may not make; `str(e)` says why and that a person must do it."""


def check(doc: str, target: str, label: str, publisher: str, asked: dict | None, resolved: dict,
          question: str, document=None) -> bool:
    """Who is behind this publish of `doc` to `target` (`asked`: the request's own settings; `resolved`: with the
    destination's and the template's). True: a person (the app's button, or a yes to `question` at the terminal),
    so it publishes as its settings say. False: an agent's publish, which goes up as a draft (the caller sets
    `draft: true`). Refused: an agent may not make it. A draft that would replace a live post asks too. With
    `agents_live` (the default) every publish goes as its settings say: True; but a person at a terminal (0.7) is
    asked again before a live publish, or a draft over a live post (`--yes` answers for a script), and Refused
    (DECLINED) on a no."""
    if person_asked():
        return True
    if agents_live() and at_terminal():
        draft = is_draft(resolved)
        if not draft or _over_live(doc, target, publisher, resolved, document):
            if not confirm(question if not draft else f"{doc} is live on {label}: put this draft in its place?"):
                raise Refused(DECLINED)
        return True
    if agents_live():
        # an agent's draft over a live post would take it down: that is an unpublish, recorded as one
        if agent() is not None and is_draft(resolved) and _over_live(doc, target, publisher, resolved, document):
            raise Refused(draft_over_live(label))
        return True
    draft = is_draft(resolved)
    over_live = _over_live(doc, target, publisher, resolved, document)
    if (not draft or over_live) and can_prompt():
        if ask(question if not draft else f"{doc} is live on {label}: put this draft in its place?"):
            return True
    problem = agent_problem(doc, target, label, publisher, asked, resolved, document)
    if problem:
        raise Refused(problem)
    return False

