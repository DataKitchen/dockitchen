"""Claude Code PostToolUse hook (2026-12-02): keep the DocKitchen Library artifact current.

After every Bash call in the workspace it rebuilds the Library (<state>/library/) if a document was created, edited or
deleted (cheap check), and, when the built page differs from the last published one, tells the Claude session to
republish it. It tells each session once per change, so it does not nag on every command.

Run as `dockitchen hook library` from the project's .claude/settings.json. `dockitchen.cli` runs it only in a
workspace whose `requires` this version meets, and always exits 0.
"""
import json
import sys


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except ValueError:
        event = {}
    from dockitchen import library
    try:
        if library.stale():
            library.build()
    except Exception as e:  # never block the session
        print(f"dockitchen library hook: {e}", file=sys.stderr)
        return 0
    if not library._pending().exists():
        return 0
    sig = library._pending().read_text().strip()
    session = event.get("session_id", "?")
    seen_f = library._out() / ".notified.json"
    try:
        seen = json.loads(seen_f.read_text()) if seen_f.exists() else {}
    except ValueError:
        seen = {}
    if seen.get(session) == sig:
        return 0
    seen[session] = sig
    seen_f.write_text(json.dumps(dict(list(seen.items())[-50:])))
    from dockitchen.workspace import settings
    s = settings()
    url = json.loads((s.state / "library.json").read_text())["url"]
    out = library._out()
    rel = (out.relative_to(s.root) if out.is_relative_to(s.root) else out).as_posix()
    msg = ("The DocKitchen Writing Library changed (a document was created, edited or deleted) and the published page is "
           f"out of date. Republish it now: Artifact publish with url={url}, file_path={rel}/index.html and "
           f"files = the map in {rel}/files.json, its paths relative to the workspace root (prefix the workspace root "
           "for an absolute path; omit capabilities so they carry forward). Then run "
           "`dockitchen library --published`.")
    if s.procedures.get("library"):
        msg += f" See {s.procedure_paths()['library']}."
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": msg}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
