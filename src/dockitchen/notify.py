"""Notifications (Step 2.4, Design call 10): tell a Slack channel or a webhook about requests, mentions and publishes.

The workspace file lists the rules:

    notify:
      - on: [request, mention, publish, publish_failed]
        kind: slack            # an incoming webhook: the body is {"text": ...}
        secret: SLACK_HOOK     # the URL is this key's value (keys.get: the environment, then the keychain)
      - on: [publish_failed]
        kind: webhook          # any receiver: the body is the payload below
        secret: OPS_HOOK

The URL lives only in the named secret, never in the workspace file: a Slack webhook keeps its token in the URL's
path. Messages name a rule by its secret's name and never show the URL or any part of it.

A rule's `kind` names a notifier, the `notifier` plugin kind (0.7): `slack` and `webhook` are bundled, and an installed
package adds more through the `dockitchen.plugins` entry-point group (`KIND = "notifier"`, `NOTIFIER`). A notifier
only shapes the message: `body(event, payload) -> dict` is the JSON this module POSTs to the rule's URL. Reading the
secret, refusing redirects and keeping the URL out of every message stay here, whoever wrote the notifier.

The payload: `{event, doc, step, by, text, comment?: {id, kind, body, assignees, mentions}, publish?: {target, path,
error}}`. Sending never raises, never runs inside a recorded step, and never changes a command's exit code or a
request's recorded result: a failed send is a warning. `DOCKITCHEN_NOTIFY=off` turns sending off (publish --pending
sets it for its subprocesses, so a publish notifies once). Nothing here is read into a prompt or a step's inputs.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Optional
from urllib.parse import unquote, urlsplit

from dockitchen.workspace import FILE, WorkspaceError

EVENTS = ("request", "mention", "publish", "publish_failed",
          # a server's own (its config's `notify:`): Task 23, then Task 28's requests to join
          "subscription_expiring", "join_request", "join_requests_closed",
          # a server's ci action (Task 36): a branch was pushed, a pull request opened, or the run failed
          "ci",
          # a server's job executor (Task 38): a job failed, or has waited over an hour in the queue
          "job_failed", "job_waiting",
          # a server's clone could not push, or could not rebase onto its remote (0.5.2)
          "git_sync_failed",
          # a server's job took a published document off its destination (0.5.2)
          "unpublished",
          # a human review before publishing (0.7, human_review.py): asked, accepted, changes asked for
          "review_requested", "review_accepted", "review_changes")
REVIEW_EVENTS = ("review_requested", "review_accepted", "review_changes")
SLACK_ID = re.compile(r"^[UW][A-Z0-9]{2,20}$")      # a Slack member ID (U012AB3CD), the only thing tagged
TAG = "\ue000"         # where a review event's line tags its person (review_payload)
KINDS = ("slack", "webhook")       # the bundled notifiers; a rule may also name an installed one (kinds())
PLUGIN_GROUP = "dockitchen.plugins"     # registry.GROUP
KIND_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")      # a well-formed notifier (plugin) name
TIMEOUT = 10
ENV_OFF = "DOCKITCHEN_NOTIFY"
URL_KEYS = ("url", "webhook", "webhook_url")
RULE_KEYS = ("on", "kind", "secret")
MAX_QUOTE = 200
MAX_ERROR = 300
_WORD = re.compile(r"^[a-z_]{1,32}$")             # a key or an event name that is safe to echo
SECRET_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$")
TOKEN_PREFIXES = ("xox", "ghp_", "gho_", "github_pat_", "sk-")      # a token where its name belongs
_HOST_PATH = re.compile(r"((?:[a-z0-9-]+\.)+[a-z]{2,})/\S+", re.IGNORECASE)
_SCP_URL = re.compile(r"[\w.+-]+@((?:[a-z0-9-]+\.)+[a-z]{2,}):\S+", re.IGNORECASE)    # git@host:org/repo.git


@dataclass(frozen=True)
class Rule:
    on: tuple[str, ...]
    kind: str
    secret: str


# -- notifiers (the `notifier` plugin kind) ---------------------------------------------------------------------------

class SlackNotifier:
    """A Slack incoming webhook: `{"text": ...}`, with Slack's `<...>` markup escaped."""
    name = "slack"

    def body(self, event: str, payload: dict) -> dict:
        tagged = payload.get("slack_text")      # a review event's text with its person tagged (<@U...>), made safe
        return {"text": tagged if isinstance(tagged, str) and tagged else _slack_text(payload["text"])}


class WebhookNotifier:
    """Any receiver: the payload itself."""
    name = "webhook"

    def body(self, event: str, payload: dict) -> dict:
        return dict(payload)


def register() -> None:
    """Add the bundled notifiers to the plugin registry (idempotent; the registry calls it)."""
    from dockitchen.plugins import registry
    for cls in (SlackNotifier, WebhookNotifier):
        if ("notifier", cls.name) not in registry._bundled:
            registry.register_bundled("notifier", cls.name, cls)


def installed_names(allow_entries=None, *, use_env: bool = True) -> tuple[str, ...]:
    """The names of the installed plugins (entry points in the `dockitchen.plugins` group) that the allowlist lets run,
    read from package metadata: nothing is imported, so no package's import-time code runs. The allowlist is the one
    in force in this process (DOCKITCHEN_PLUGINS_ALLOW), or with `use_env=False` a server config's `plugins: allow:`
    entries (`allow_entries`; None: no allowlist). An entry point's kind is not known without importing it, so a name
    here may turn out not to be a notifier: sending says so (a warning), and so do `doctor` and `dockitchen plugins`."""
    import importlib.metadata
    from dockitchen.plugins import allow
    if use_env:
        environ = os.environ
    else:
        value = allow.env_value(allow_entries)
        environ = {} if value is None else {allow.ENV: value}
    try:
        eps = list(importlib.metadata.entry_points(group=PLUGIN_GROUP))
    except Exception:  # noqa: BLE001 - a broken install has no installed names
        return ()
    return tuple(sorted({ep.name for ep in eps
                         if allow.refusal(ep.name, getattr(getattr(ep, "dist", None), "version", None), environ) is None}))


def kinds(allow_entries=None, *, use_env: bool = True) -> tuple[str, ...]:
    """The notifier names a rule may give, judged by name only (installed_names: nothing is imported): the bundled
    ones, then the installed plugins the allowlist lets run."""
    return KINDS + tuple(n for n in installed_names(allow_entries, use_env=use_env) if n not in KINDS)


def notifier(kind: str):
    """The notifier a rule's `kind` names, built (a class is built with no arguments). _Refused (a ValueError) when
    none is."""
    from dockitchen.plugins import registry
    try:
        obj = registry.find("notifier", kind).obj
    except registry.PluginError as e:
        raise _Refused(f"no notifier {kind}: {e.reason}") from None
    obj = obj() if isinstance(obj, type) else obj
    if not callable(getattr(obj, "body", None)):
        raise _Refused(f"notifier {kind} has no body(event, payload)")
    return obj


def _body(rule: Rule, event: str, payload: dict, text: str) -> dict:
    """What `rule` POSTs: its notifier's body for the payload (its `text` filled in), which must be a JSON object."""
    out = notifier(rule.kind).body(event, {**payload, "text": text})
    if not isinstance(out, dict):
        raise _Refused(f"notifier {rule.kind} returned no JSON object")
    return out


def _no_url(src: str) -> str:
    where = "the workspace file" if src == FILE else src
    return f"notify: put the URL in a secret (secret: <name>), never in {where}"


def _has_url(value, seen: set[int] | None = None, src: str = FILE) -> bool:
    """Does any key or value of `value` (nested) hold `://`? Such a text is never echoed. A YAML anchor that holds
    itself is followed once (WorkspaceError: not plain data)."""
    seen = set() if seen is None else seen
    if isinstance(value, (dict, list, tuple)):
        if id(value) in seen:
            raise WorkspaceError(f"{src}: notify is not plain data (an entry holds itself)")
        seen.add(id(value))
    if isinstance(value, dict):
        return any(_has_url(k, seen, src) or _has_url(v, seen, src) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_has_url(v, seen, src) for v in value)
    return "://" in str(value)


def _echo(word) -> str:
    """A key or an event name as a message may show it: only a plain lower-case word; anything else could be a
    secret pasted in the wrong place."""
    return repr(word) if isinstance(word, str) and _WORD.match(word) else "(not shown)"


def scrub_error(text: str) -> str:
    """An error text as a notification shows it: URLs scrubbed (jsonout.scrub), then any `host/path` left (a URL
    without its scheme) cut to `host/***`, and an scp-style remote (`git@host:org/repo.git`) to `host:***`."""
    from dockitchen.jsonout import scrub
    return _HOST_PATH.sub(r"\1/***", _SCP_URL.sub(r"\1:***", scrub(text)))


def _rule(n: int, item, src: str = FILE, known: tuple[str, ...] | None = None) -> Rule:
    where = f"{src}: notify entry {n}"
    if not isinstance(item, dict):
        raise WorkspaceError(f"{where} must be a mapping of on, kind and secret")
    if any(k in item for k in URL_KEYS) or _has_url(item, src=src):
        raise WorkspaceError(_no_url(src))
    if any(k is True for k in item):     # YAML 1.1 (yaml.safe_load) reads a bare `on:` key as the boolean true
        if "on" in item:
            raise WorkspaceError(f"{where}: on is set twice (on: and \"on\":); keep one")
        item = {("on" if k is True else k): v for k, v in item.items()}
    unknown = [k for k in item if k not in RULE_KEYS]
    if unknown:
        raise WorkspaceError(f"{where}: unknown key {_echo(unknown[0])}; a rule has on, kind and secret")
    on = item.get("on")
    on = [on] if isinstance(on, str) else on
    if not isinstance(on, list) or not on or not all(isinstance(e, str) for e in on):
        raise WorkspaceError(f"{where}: on must list events, some of {', '.join(EVENTS)}")
    bad = [e for e in on if e not in EVENTS]
    if bad:
        raise WorkspaceError(f"{where}: unknown event {_echo(bad[0])}; one of {', '.join(EVENTS)}")
    kind = item.get("kind")
    if not isinstance(kind, str) or not KIND_RE.match(kind):
        raise WorkspaceError(f"{where}: kind must be a notifier's name, such as slack or webhook (letters, digits, "
                             f"_ . -)")
    if known is not None and kind not in known:
        raise WorkspaceError(f"{where}: kind {_echo(kind)} is not a notifier this server runs: one of "
                             f"{', '.join(known)}; an installed notifier must be named in plugins: allow:")
    secret = item.get("secret")
    if not isinstance(secret, str) or not secret.strip():
        raise WorkspaceError(f"{where} needs secret: the name of the key that holds the URL")
    if "://" in secret or "/" in secret or "?" in secret:   # the URL itself where its name belongs; never echoed
        raise WorkspaceError(_no_url(src))
    name = secret.strip()
    if not SECRET_RE.match(name) or name.lower().startswith(TOKEN_PREFIXES):   # a token, not a name; never echoed
        raise WorkspaceError(f"{where}: secret must be the name of a key (letters, digits, _ . -; at most 64), not "
                             f"the secret itself")
    return Rule(on=tuple(dict.fromkeys(on)), kind=kind, secret=secret.strip())


def rules_from(value, src: str = FILE, known: tuple[str, ...] | None = None) -> tuple[Rule, ...]:
    """A `notify:` (the workspace file's, or a server config's: `src` names the file in messages) as rules (() when
    absent). WorkspaceError for anything else than a list of `{on, kind, secret}`, an unknown event, a malformed kind,
    a missing secret, or a URL in the file. No message shows a value that could be the URL. `on` may be the key `"on"`
    or the boolean true, which is what YAML 1.1 makes of a bare `on:`; a rule with both is refused.

    A kind is checked by name only and nothing is imported (0.7): with `known` (a server config: kinds()) it must be
    one of those names; without (a workspace file, and every rule read again to send) any well-formed name is
    accepted, and an unknown or blocked notifier is reported per rule when sending (a warning), by `doctor` and by
    `dockitchen plugins` (rule_problems)."""
    if value is None:
        return ()
    if not isinstance(value, list):
        raise WorkspaceError(f"{src}: notify must be a list of {{on, kind, secret}} entries")
    return tuple(_rule(n, item, src, known) for n, item in enumerate(value, 1))


def rule_refusals(rules) -> list[tuple[int, Rule, str]]:
    """(entry number, rule, why) for each rule whose kind names no notifier this process may run (unknown, blocked by
    the allowlist, broken, or not a notifier). Finding a notifier imports the installed plugins the allowlist in force
    lets run: call this only once that allowlist is set (doctor, dockitchen plugins), never while a config loads."""
    from dockitchen.plugins import registry
    out = []
    for n, r in enumerate(rules, 1):
        try:
            registry.find("notifier", r.kind)
        except registry.PluginError as e:
            out.append((n, r, e.reason))
    return out


def rule_problems(rules, src: str = FILE) -> list[str]:
    """rule_refusals as one line each, for `doctor`."""
    where = "the workspace file" if src == FILE else src
    return [f"notify entry {n} in {where} (secret {r.secret}): no notifier {r.kind}: {why}; its notifications are "
            f"not sent" for n, r, why in rule_refusals(rules)]


# -- messages -------------------------------------------------------------------------------------------------------

def _one_line(text, limit: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[:limit]


def text_for(event: str, payload: dict) -> str:
    """The one-line message of `event`."""
    doc, step, by = payload.get("doc"), payload.get("step"), payload.get("by") or "someone"
    c = payload.get("comment") or {}
    p = payload.get("publish") or {}
    if event == "request":
        who = ", ".join(c.get("assignees") or []) or "someone"
        return f"DocKitchen: {by} asked {who} for a review of {doc} ({step}): {_one_line(c.get('body'), MAX_QUOTE)}"
    if event == "mention":
        who = ", ".join(c.get("mentions") or []) or "someone"
        return f"DocKitchen: {by} mentioned {who} on {doc} ({step}): {_one_line(c.get('body'), MAX_QUOTE)}"
    if event == "publish":
        where = f": {p['path']}" if p.get("path") else ""
        return f"DocKitchen: published {doc} ({step}) to {p.get('target')}{where}"
    if event == "publish_failed":
        return (f"DocKitchen: publishing {doc} to {p.get('target')} failed: "
                f"{scrub_error(_one_line(p.get('error'), MAX_ERROR))}")
    if event in ("subscription_expiring", "join_request", "join_requests_closed", "ci", "job_failed",
                 "job_waiting", "git_sync_failed", *REVIEW_EVENTS):
        return _one_line(payload.get("text"), 400)
    raise ValueError(f"unknown event {event!r}")


def payload(event: str, doc: str, step: Optional[str], by: Optional[str], *, comment: Optional[dict] = None,
            publish: Optional[dict] = None) -> dict:
    """The event's payload, its `text` filled in."""
    out = {"event": event, "doc": doc, "step": step, "by": by}
    extra = {}
    if comment is not None:
        extra["comment"] = {k: comment.get(k) for k in ("id", "kind", "body", "assignees", "mentions")}
    if publish is not None:
        extra["publish"] = {k: publish.get(k) for k in ("target", "path", "error")}
        if extra["publish"]["error"] is not None:      # a URL in an error keeps its host only
            extra["publish"]["error"] = scrub_error(str(extra["publish"]["error"]))
    out["text"] = text_for(event, {**out, **extra})
    return {**out, **extra}


def review_payload(event: str, doc: str, c, text: str, *, tagged: Optional[str] = None,
                   slack_id: Optional[str] = None, url: Optional[str] = None) -> dict:
    """A review event's payload: `text` names the person. With `tagged` (the same line with TAG where the person is
    tagged) and `slack_id` (a member ID, SLACK_ID), `slack_text` is that line with them tagged (`<@U...>`) and every
    other character escaped as Slack wants. Without an ID, Slack gets `text`, naming them in plain words."""
    body = c.to_dict() if hasattr(c, "to_dict") else dict(c or {})
    out = {"event": event, "doc": doc, "step": body.get("step"), "by": body.get("author"), "text": text,
           "comment": {k: body.get(k) for k in ("id", "kind", "body", "assignees", "mentions")},
           "review": {k: (body.get("review") or {}).get(k) for k in ("to", "answer", "step")}}
    if url:
        out["url"] = url
    if tagged and TAG in tagged and slack_id and SLACK_ID.fullmatch(slack_id):
        out["slack_text"] = _slack_text(tagged).replace(TAG, f"<@{slack_id}>")
    return out


# -- sending --------------------------------------------------------------------------------------------------------

def off() -> bool:
    return (os.environ.get(ENV_OFF) or "").strip().lower() == "off"


def _rules() -> tuple[Rule, ...]:
    from dockitchen import workspace
    s = workspace.current()
    return s.notify if s is not None else ()


def _slack_text(text: str) -> str:
    """Slack reads `<...>` as links and mentions (`<!channel>`): a comment's words stay words."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _hidden(text: str, url: str) -> str:
    """`text` with no part of `url` that could carry a secret: the webhook publisher's sanitizer, then the URL as
    shown (which keeps the path, where Slack keeps its token) and the path itself as `***`."""
    from dockitchen.publishers.webhook import shown
    u = urlsplit(url)
    for part in (url, repr(url)[1:-1], shown(url), u.path, repr(u.path)[1:-1], unquote(u.path), u.query,
                 unquote(u.query), u.username, u.password, u.fragment):
        if part and part != "/" and len(part) > 1:
            text = text.replace(part, "***")
    return text


class _Refused(ValueError):
    """A send refused with a fixed message that holds no part of the URL."""


def _reason(err: BaseException, url: str) -> str:
    """Why a send failed, with no part of the URL in it. Only our own fixed messages, an HTTP status and a network
    error's reason are shown; anything else (a library's message may quote the URL, even escaped) is its type name."""
    from dockitchen.publishers.webhook import safe_reason
    try:
        if isinstance(err, _Refused):
            return str(err)
        if isinstance(err, urllib.error.HTTPError):
            return f"answered {err.code}"
        if isinstance(err, urllib.error.URLError) or (isinstance(err, OSError) and not isinstance(err, ValueError)):
            return _hidden(safe_reason(err, url), url) or type(err).__name__
    except Exception:  # noqa: BLE001
        pass
    return type(err).__name__


def _post(url: str, body: dict) -> None:
    from dockitchen.publishers.webhook import _NoRedirect
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        raise _Refused("the secret's value has a space, a line break or a control character")
    try:
        parts = urlsplit(url)
    except ValueError:
        raise _Refused("the secret's value is not a valid address") from None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise _Refused("the secret's value is not an http or https address")
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"},  # noqa: S310 (checked)
                                 method="POST")
    with urllib.request.build_opener(_NoRedirect).open(req, timeout=TIMEOUT) as resp:
        status = resp.status
    if not 200 <= status < 300:
        raise _Refused(f"answered {status}")


def secrets_env(root) -> dict[str, str]:
    """{secret name: its value} for the workspace's notify rules whose secret this process has (the environment, then
    the keychain): what a server hands the child that runs a `comment` command, so a request or a mention it makes is
    sent (0.7: before, the child had none of the server's variables, so a team server never sent them). Only the
    secrets of the rules a comment command can set off (they hear `request`, `mention` or a review event), nothing
    else; {} when the workspace file does not load. Never raises."""
    from dockitchen import keys, workspace
    out: dict[str, str] = {}
    try:
        rules = workspace.settings(root).notify
    except Exception:  # noqa: BLE001
        return out
    for r in rules:
        if not any(listens(r, e) for e in ("request", "mention", *REVIEW_EVENTS)):
            continue
        try:
            value = keys.get(r.secret) if SECRET_RE.match(r.secret or "") else None
        except Exception:  # noqa: BLE001
            value = None
        if value:
            out[r.secret] = value
    return out


def listens(rule: Rule, event: str) -> bool:
    """Does `rule` hear `event`? A rule that hears `request` hears a review request's events too (0.7): a workspace
    that tells Slack about requests is told about review requests and their answers without changing its file."""
    return event in rule.on or (event in REVIEW_EVENTS and "request" in rule.on)


def send(event: str, payload: dict) -> list[str]:
    """Send `event` to every rule whose `on` has it; the failures, each also a warning. Never raises."""
    failures: list[str] = []
    try:
        if off():
            return failures
        rules = [r for r in _rules() if listens(r, event)]
    except Exception as e:  # noqa: BLE001 - a notification never stops a command
        rules = []
        failures.append(f"notifications not sent: {type(e).__name__}")
    from dockitchen import jsonout, keys
    if not rules:
        for f in failures:
            jsonout.warn(f)
        return failures
    text = payload.get("text") or text_for(event, payload)
    for r in rules:
        url = None
        try:
            url = keys.get(r.secret)
            if not url:
                raise LookupError(f"secret {r.secret} is not set (environment variable or keychain entry)")
            _post(url, _body(r, event, payload, text))
        except Exception as e:  # noqa: BLE001 - a failed send is a warning, whatever it was
            why = str(e) if isinstance(e, LookupError) else _reason(e, url or "")
            msg = f"notification {r.kind} (secret {r.secret}) failed: {why}"
            failures.append(msg)
            jsonout.warn(msg)
    return failures


def send_to(rules, event: str, payload: dict) -> list[str]:
    """Send `event` to the rules in `rules` that list it, as `send` does for the workspace's: a server's rules come from
    its own configuration. The failures, each also a warning. Never raises."""
    failures: list[str] = []
    from dockitchen import jsonout, keys
    text = payload.get("text") or text_for(event, payload)
    for r in (r for r in rules if listens(r, event)):
        url = None
        try:
            if off():
                break
            url = keys.get(r.secret)
            if not url:
                raise LookupError(f"secret {r.secret} is not set (environment variable or keychain entry)")
            _post(url, _body(r, event, payload, text))
        except Exception as e:  # noqa: BLE001 - a failed send is a warning, whatever it was
            why = str(e) if isinstance(e, LookupError) else _reason(e, url or "")
            msg = f"notification {r.kind} (secret {r.secret}) failed: {why}"
            failures.append(msg)
            jsonout.warn(msg)
    return failures


def comment_events(doc: str, c) -> list[str]:
    """After a comment is saved: `request` for a request, `mention` when the body names someone with @."""
    out: list[str] = []
    body = c.to_dict()
    if c.kind == "request" and getattr(c, "review", None):     # a review request: its own event (human_review.py)
        if os.environ.get("DOCKITCHEN_SERVER") != "1":          # a server sends it itself, with the reviewer tagged
            from dockitchen import human_review
            text = human_review.event_text("review_requested", doc, c)
            out += send("review_requested", review_payload("review_requested", doc, c, text))
    elif c.kind == "request":
        out += send("request", payload("request", doc, c.step, c.author, comment=body))
    if c.mentions:
        out += send("mention", payload("mention", doc, c.step, c.author, comment=body))
    return out


def publish_event(doc: str, step: Optional[str], by: Optional[str], target: Optional[str], *,
                  path: Optional[str] = None, error: Optional[str] = None) -> list[str]:
    """After a publish: `publish` when it worked, `publish_failed` (with the error) when it did not."""
    event = "publish_failed" if error else "publish"
    return send(event, payload(event, doc, step, by, publish={"target": target, "path": path, "error": error}))
