"""The `dockitchen` command: the engine's subcommands, plus forwarding subcommands for the page and publish tools."""
import argparse
import importlib
import sys

from dockitchen import __version__, jsonout

TAGLINE = "DocKitchen: Repeatable content, made by your team with AI."

# dockitchen <name> <args> calls dockitchen.<module>.main(<args>)
FORWARDING = {
    "canvas": ("flow_canvas", "build a document's flow canvas"),
    "library": ("library", "build the Library page"),
    "publish-queue": ("publish_queue", "request or process publishes"),
    "meta-review": ("meta_review", "pick the review points to apply"),
    "think": ("think", "one model call on your notes: suggest-template | angles | questions | reader | outline"),
    "gdoc-export": ("gdoc_export", "export a document as .docx for Google Docs"),
    "leaks": ("leaks", "look for leak words in a repo's tracked files (--history: commits too)"),
    "site": ("site_cli", "build the web site from the site folder (build), check its pages (check) or write its Pages workflow (workflow)"),
    "github-action": ("github_action", "run one DocKitchen GitHub Action mode: test, publish or ci"),
    "view": ("view", "show a document's step graph (read-only; --open, --mermaid, --ascii)"),
    "review-points": ("review_points", "list a review step's numbered points (who, number, severity, picked)"),
    "docs": ("docs_cmd", "list the workspace's documents: template, main and current step, published targets"),
    "job": ("jobs", "background jobs: list | status <id> | result <id> | cancel <id>"),
    "sync": ("sync_cmd", "pull (rebasing a diverged branch) and push the workspace's repo: --pull, --push"),
    "trust": ("trust", "approve code from a workspace, template or org pack before it runs: list | approve | forget"),
    "serve": ("server.cli", "run the DocKitchen server for one instance: --config FILE [--single-user] [--state-dir] [--bind]"),
    "check-writer": ("onlywriter", "warn about commits that changed a team document outside the server (--base, --head, --signers; warn-only)"),
    "audit": ("audit", "list everything in the workspace that can run code and every network host DocKitchen will talk to"),
    "pack": ("packs.cli", "content packs (reviewers, voices, templates): add, update, remove, list, use; new, share; check <path> runs the pack rules on a folder"),
    "search": ("packs.search_cli", "find packs and plugins in the public index and the workspace's private indexes"),
    "start": ("start_cmd", "open DocKitchen on this computer: makes ~/DocKitchen the first time, then starts it and opens your browser"),
}

# Retired commands (Step 2.6, Task 25): each prints what replaced it and exits 2, whatever its arguments.
RETIRED = {
    "app": "replaced by `dockitchen serve --single-user`",
    "mcp": "replaced by `dockitchen serve --single-user`",
}

# dockitchen <name> <args> calls dockitchen.setup_cli.<function>(<args>): setting a workspace up, and committing in it
SETUP = {
    "init": ("init_cmd", "make a new workspace in an empty folder"),
    "clone": ("clone_cmd", "clone a workspace repo and name it"),
    "connect": ("connect", "connect git: name, clone or make a workspace, then check fetch and push; connect model: backends and keys"),
    "commit": ("commit_cmd", "commit paths in the workspace's repo (Requested-by, --push)"),
    "org": ("org_cmd", "the workspace's org pack: status | fetch | update [--rev <sha>]"),
    "doctor": ("doctor_cmd", "check the install and the workspace: version, requires, org pack, model backends"),
}


def _parser() -> argparse.ArgumentParser:
    """The top-level help: the engine's subcommands (with their help lines) and the forwarding ones."""
    from dockitchen.engine import cli as engine_cli
    ap = argparse.ArgumentParser(prog="dockitchen", description=TAGLINE)
    ap.add_argument("--version", action="version", version=f"dockitchen {__version__}")
    ap.add_argument("--workspace", metavar="NAME|PATH", help="the workspace to use: a name from `dockitchen workspace list` or a path")
    ap.add_argument("--respect-claims", action="store_true",
                    help="refuse (exit 2) to change a document someone else claimed (also DOCKITCHEN_RESPECT_CLAIMS=1)")
    sub = ap.add_subparsers(dest="cmd", metavar="<command>")
    engine_sub = next(a for a in engine_cli._parser()._actions if isinstance(a, argparse._SubParsersAction))
    for choice in engine_sub._choices_actions:
        sub.add_parser(choice.dest, help=choice.help)
    for name, (_, help) in {**FORWARDING, **SETUP}.items():
        sub.add_parser(name, help=help)
    sub.add_parser("plugins", help="list the plugins of every kind (backend, step, destination, image_maker, notifier), "
                                   "where each came from and whether it may run ([--config FILE] [--json])")
    from dockitchen.plugins.registry import KINDS as PLUGIN_KINDS
    sub.add_parser("plugin", help=f"plugin tools: check <name> [--kind {'|'.join(PLUGIN_KINDS)}] runs the contract "
                                  f"checks; new <kind> <name> makes a starter package")
    sub.add_parser("workspace", help="show the workspace and its paths ([--json]); list | add | use | remove")
    sub.add_parser("hook", help="run a Claude Code hook: " + ", ".join(HOOKS) + " (exits 0; silent without a usable workspace)")
    return ap


# dockitchen hook <name> calls dockitchen.hooks.<module>.main(): Claude Code hooks. They always exit 0 and stay silent
# when there is no usable workspace (a bad --workspace or $DOCKITCHEN_WORKSPACE, none at all, or one whose `requires`
# this version does not meet): a hook must never block or nag a session.
HOOKS = {
    "library": ("library_hook", "keep the Library current; tell the session when to republish it (PostToolUse)"),
}

# Commands that run whatever the workspace's `requires` says: they show it, set a workspace up, or must stay silent.
NO_REQUIRES_CHECK = {"workspace", "init", "clone", "connect", "hook", "doctor", "leaks", *RETIRED,
                     "serve", "audit",     # audit: reads what is there, never fetches a pinned pack
                     "start"}              # start: makes its own workspace from the starter kit


def _check_requires(argv: list[str]) -> None:
    """Refuse (WorkspaceError, one line) when the workspace needs a newer dockitchen. Outside any workspace there is
    nothing to check; the command itself says what is missing."""
    if not argv or argv[0].startswith("-") or argv[0] in NO_REQUIRES_CHECK:     # --version, --help, the exempt
        return
    from dockitchen import workspace
    try:
        s = workspace.settings()
    except workspace.WorkspaceError:
        return
    workspace.check_requires(s, __version__)


def _take_workspace_flag(argv: list[str]) -> tuple[str | None, list[str]]:
    """Pull the global `--workspace <name|path>` (or `--workspace=<x>`) out of argv, wherever it stands."""
    out, value, i = [], None, 0
    while i < len(argv):
        a = argv[i]
        if a == "--workspace":
            if i + 1 >= len(argv):
                raise SystemExit("dockitchen: --workspace needs a workspace name or path")
            value, i = argv[i + 1], i + 2
            continue
        if a.startswith("--workspace="):
            value, i = a.split("=", 1)[1], i + 1
            continue
        out.append(a)
        i += 1
    return value, out


RESPECT_CLAIMS = "--respect-claims"


def _take_respect_claims(argv: list[str]) -> tuple[bool, list[str]]:
    """Pull the global `--respect-claims` out of argv, wherever it stands before `--`."""
    head = argv[:argv.index("--")] if "--" in argv else argv
    if RESPECT_CLAIMS not in head:
        return False, argv
    return True, [a for a in head if a != RESPECT_CLAIMS] + argv[len(head):]


def _is_hook(argv: list[str]) -> bool:
    """Is this `dockitchen [--workspace X] hook ...`? Decided before the flag is resolved (Parked T4-m1)."""
    i = 0
    while i < len(argv) and (argv[i].startswith("--workspace") or argv[i] == RESPECT_CLAIMS):
        i += 1 if "=" in argv[i] or argv[i] == RESPECT_CLAIMS else 2
    return i < len(argv) and argv[i] == "hook"


def _hook(argv: list[str]) -> int:
    """`dockitchen hook <name>`: exit 0 whatever happens in the workspace; only a wrong hook name is an error."""
    import os
    from dockitchen import workspace
    try:
        flag, argv = _take_workspace_flag(argv)
    except SystemExit:          # `--workspace` with no value: a bad workspace, so nothing to do
        return 0
    argv = _take_respect_claims(argv)[1]
    name = argv[1] if len(argv) > 1 else None
    if name in ("-h", "--help", None):
        usage = "usage: dockitchen [--workspace NAME|PATH] hook {" + ",".join(HOOKS) + "}"
        print(usage, file=sys.stdout if name else sys.stderr)
        return 0 if name else 2
    if name not in HOOKS:
        print(f"dockitchen hook: unknown hook {name!r}; known: {', '.join(HOOKS)}", file=sys.stderr)
        return 2
    saved = os.environ.get(workspace.ENV)
    from dockitchen.plugins import registry
    try:
        if flag is not None:
            os.environ[workspace.ENV] = str(workspace.resolve(flag))
        with registry.no_clash_scan():      # a hook runs on every tool call: no built-in name clash scan
            s = workspace.settings()
            if not workspace.requires_status(s, __version__)["ok"]:
                return 0
            module = importlib.import_module(f"dockitchen.hooks.{HOOKS[name][0]}")
            module.main()
    except (Exception, SystemExit):     # no workspace, an unknown one, a broken file: a hook never fails the session
        pass
    finally:
        if saved is None:
            os.environ.pop(workspace.ENV, None)
        else:
            os.environ[workspace.ENV] = saved
    return 0


_depth = 0      # main() runs inside itself (github-action, batch): only the outermost call says where to get help


def main(argv: list[str] | None = None) -> int:
    global _depth
    _depth += 1
    try:
        return _outer_main(argv)
    finally:
        _depth -= 1


def _outer_main(argv: list[str] | None) -> int:
    import os
    import traceback
    from dockitchen import support, workspace
    argv = sys.argv[1:] if argv is None else list(argv)
    from dockitchen import portable
    portable.ensure_git_on_path()       # Windows: the installer's MinGit, when no other Git is installed
    code = portable.utf8_rerun(argv)
    if code is not None:
        return code
    if _is_hook(argv):
        return _hook(argv)
    from dockitchen import claims
    saved = os.environ.get(workspace.ENV)
    saved_respect = os.environ.get(claims.ENV_RESPECT)
    saved_trust = os.environ.get("DOCKITCHEN_TRUST")      # trust.ENV, which --trust-all sets for this run

    def resolved_main(argv: list[str]) -> int:
        if flag is not None:        # the flag wins over $DOCKITCHEN_WORKSPACE; child processes inherit it
            os.environ[workspace.ENV] = str(workspace.resolve(flag))
        try:
            return _main(argv)
        finally:
            if _depth == 1:         # whatever it did: readers in other processes look again (changestamp.py)
                from dockitchen import changestamp
                changestamp.bump_current()
    try:
        if "--trust-all" in (argv[:argv.index("--")] if "--" in argv else argv):    # sets DOCKITCHEN_TRUST=all
            from dockitchen import trust
            argv = trust.take_flag(argv)
        flag, argv = _take_workspace_flag(argv)
        respect, argv = _take_respect_claims(argv)
        if respect:                 # child processes inherit it
            os.environ[claims.ENV_RESPECT] = "1"
        json_on, argv = jsonout.take_json_flag(argv)
        if json_on:                 # one JSON object on stdout (jsonout.py)
            return jsonout.run(argv, resolved_main)
        try:
            return resolved_main(argv)
        except Exception as e:      # noqa: BLE001 - only a usage limit (backends/limits.py) is turned into an exit code
            if getattr(e, "exit_code", None) != 75:
                if _depth > 1 or isinstance(e, workspace.WorkspaceError):
                    raise
                traceback.print_exc()       # an unexpected error: the traceback, then where to get help, exit 1 as before
                support.say_where_to_get_help()
                return 1
            print(f"error: {e}", file=sys.stderr)
            return 75
    except workspace.WorkspaceError as e:   # no workspace, an unknown one, or one needing a newer dockitchen
        print(e, file=sys.stderr)
        if argv and argv[0] == "doctor" and _depth == 1:
            support.say_where_to_get_help()
        return 2
    finally:
        if saved is None:
            os.environ.pop(workspace.ENV, None)
        else:
            os.environ[workspace.ENV] = saved
        if saved_respect is None:
            os.environ.pop(claims.ENV_RESPECT, None)
        else:
            os.environ[claims.ENV_RESPECT] = saved_respect
        if saved_trust is None:
            os.environ.pop("DOCKITCHEN_TRUST", None)
        else:
            os.environ["DOCKITCHEN_TRUST"] = saved_trust


def first_run_offer() -> int | None:
    """`dockitchen` with no arguments and no workspace anywhere: print the help and point at `dockitchen start`, which
    makes a workspace on this computer. None means "not a first run": the caller prints the help."""
    import os
    from dockitchen import userconfig, workspace
    if os.environ.get(workspace.ENV) or userconfig.load()["workspaces"]:
        return None
    try:
        workspace.workspace_root()
        return None
    except workspace.WorkspaceError:
        pass
    _parser().print_help()
    print("\nNo workspace yet: run dockitchen start")
    return 0


def _with_publishers_map(won: list, lost: list) -> tuple[list, list]:
    """A `publishers:` map entry (workspace or pack) wins over every destination plugin of its name at publish time
    (publishers.get_publisher, Ruling T8a), except a built-in, which always wins (0.7, decision B: the entry is listed
    as refused, publishers.map_clashes): list it as `publishers:<path>` and the registry's winner as shadowed."""
    from dockitchen import publishers
    from dockitchen.plugins import registry
    from dockitchen.workspace import current
    s = current()
    clash = {e.name for e in publishers.map_clashes()}
    legacy = {name: registry.Plugin(name, "destination", registry.API_VERSION, f"publishers:{path}", None)
              for name, path in (s.publishers if s is not None else {}).items() if name not in clash}
    if not legacy:
        return won, lost
    out, extra = [], []
    for p in won:
        if p.kind == "destination" and p.name in legacy:
            extra.append((legacy[p.name], p))
            out.append(legacy.pop(p.name))
        else:
            out.append(p)
    out += legacy.values()
    out.sort(key=lambda p: (p.kind, p.name))
    return out, [*extra, *lost]


def _notify_refusals(cfg) -> list:
    """A `notify:` rule (the workspace's, and with --config that server config's) whose kind names no notifier that
    may run here, as registry.PluginError rows: the workspace loads with any well-formed kind (0.7 review), so this
    and `doctor` say which rules send nothing."""
    from dockitchen import notify
    from dockitchen.plugins import registry
    from dockitchen.workspace import current
    s = current()
    sets = [("notify:", s.notify if s is not None else ())]
    if cfg is not None:
        try:
            sets.append((f"notify:{cfg.config_path} ", notify.rules_from(list(cfg.notify))))
        except Exception:  # noqa: BLE001 - the config loaded, so its rules are good
            pass
    return [registry.PluginError(r.kind, f"no notifier {r.kind} (secret {r.secret}): {why}; its notifications are "
                                         f"not sent", "notifier", f"{head}entry {n}")
            for head, rules in sets for n, r, why in notify.rule_refusals(rules)]


def _plugins(argv: list[str]) -> int:
    """`dockitchen plugins [--config FILE] [--json]`: one `kind name source  (allowed: why)` line per plugin that won (a
    `publishers:` map entry wins over a destination plugin of its name), then what it shadowed, what the server's
    allowlist blocked and what was refused. `--config` judges installed plugins by that server config's allowlist."""
    import json
    import os
    from dockitchen.plugins import allow, registry
    ap = argparse.ArgumentParser(prog="dockitchen plugins",
                                 description="List the plugins, where each came from and whether it may run.")
    ap.add_argument("--config", metavar="FILE", help="a server config: show what that server's plugins: allow: lets run")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    cfg = None
    if args.config:
        from dockitchen.server import config as server_config
        try:
            cfg = server_config.load(argparse.Namespace(config=args.config))
        except (OSError, ValueError) as e:
            print(f"dockitchen plugins: {args.config}: {e}", file=sys.stderr)
            return 2
        value = allow.env_value(server_config.plugins_allow(cfg))
        os.environ.pop(allow.ENV, None)
        if value is not None:
            os.environ[allow.ENV] = value
        registry._reset()
    won, lost = _with_publishers_map(registry.all_plugins(), registry.shadowed())
    from dockitchen import publishers
    refused = registry.refused()
    bad = [e for e in refused if not isinstance(e, registry.PluginBlocked)] + publishers.map_clashes() \
        + _notify_refusals(cfg if args.config else None)
    blocked = [e for e in refused if isinstance(e, registry.PluginBlocked)]
    if args.json:
        row = lambda p: {"kind": p.kind, "name": p.name, "source": p.source, "api_version": p.api_version,  # noqa: E731
                         "api": p.api}
        err = lambda e: {"name": e.name, "kind": e.kind, "source": e.source, "reason": e.reason}  # noqa: E731
        print(json.dumps({"plugins": [{**row(p), "allowed": True, "why": allow.why(p.source)} for p in won],
                          "shadowed": [{**row(w), "shadows": row(l)} for w, l in lost],
                          "blocked": [err(e) for e in blocked],
                          "refused": [err(e) for e in bad]}, indent=2))
        return 0
    for p in won:
        print(f"{p.kind} {p.name} {p.source}  (allowed: {allow.why(p.source)})")
    if lost:
        print("shadowed:")
        for w, l in lost:
            print(f"  {l.kind} {l.name} {l.source} (shadowed by {w.source})")
    if blocked:
        print("blocked:")
        for e in blocked:
            print(f"  {e.kind or '?'} {e.name} {e.source or '?'}: {e.reason}")
    if bad:
        print("refused:")
        for e in bad:
            print(f"  {e.kind or '?'} {e.name} {e.source or '?'}: {e.reason}")
    return 0


def _defaults_maker_problems(name: str) -> list[str]:
    """A malformed `defaults.image_maker` that names this plugin (0.2.11): the workspace still loads and documents
    read it as no maker, so `plugin check` says what is wrong."""
    from dockitchen.engine import image_maker as im
    from dockitchen.workspace import WorkspaceError, settings
    try:
        s = settings()
    except WorkspaceError:
        return []
    value = s.defaults.get("image_maker") if s is not None else None
    if (value.get("plugin") if isinstance(value, dict) else value) != name:
        return []
    return [f"step {name}: {e}" for e in im.errors(value, "defaults.image_maker")]


def _plugin(argv: list[str]) -> int:
    """`dockitchen plugin check <name> [--kind K]`: run the contract checks; exit 1 and print each problem. `plugin new`
    goes to plugin_kit.command."""
    from dockitchen.plugins import registry
    from dockitchen.testing import contract
    ap = argparse.ArgumentParser(prog="dockitchen plugin", description="Plugin tools.")
    sp = ap.add_subparsers(dest="action", required=True)
    c = sp.add_parser("check", help="check a plugin against its contract (no model or network call)")
    c.add_argument("name")
    c.add_argument("--kind", choices=registry.KINDS, help="only this kind (default: every kind that has the name)")
    sp.add_parser("new", help="make a starter package for a plugin: new <kind> <name> [--dir FOLDER] (0.7 P4)",
                  add_help=False)
    if argv and argv[0] == "new":
        from dockitchen import plugin_kit
        return plugin_kit.command(argv[1:])
    args = ap.parse_args(argv)
    problems = contract.check(args.name, args.kind) + _defaults_maker_problems(args.name)
    notes = contract.notes(args.name, args.kind)
    for p in problems:
        print(p)
    for n in notes:
        print(f"note: {n}")
    if not problems:
        print(f"plugin {args.name}: ok")
    jsonout.put(name=args.name, problems=list(problems), notes=list(notes))
    return 1 if problems else 0


def _main(argv: list[str] | None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] in RETIRED:
        print(f"dockitchen {argv[0]}: {RETIRED[argv[0]]}", file=sys.stderr)
        return 2
    _check_requires(argv)
    if argv and argv[0] == "workspace":
        from dockitchen import workspace
        return workspace.main(argv[1:])
    if argv and argv[0] == "plugins":
        return _plugins(argv[1:])
    if argv and argv[0] == "plugin":
        return _plugin(argv[1:])
    if argv and argv[0] in SETUP:
        from dockitchen import setup_cli
        return getattr(setup_cli, SETUP[argv[0]][0])(argv[1:]) or 0
    if argv and argv[0] in FORWARDING:
        module = importlib.import_module(f"dockitchen.{FORWARDING[argv[0]][0]}")
        return module.main(argv[1:]) or 0
    if not argv:
        done = first_run_offer()
        if done is not None:
            return done
    if not argv or argv[0].startswith("-"):
        ap = _parser()
        ap.parse_args(argv)     # --help and --version exit here
        ap.print_help()
        return 0
    from dockitchen.engine import cli as engine_cli
    return engine_cli.main(argv)
