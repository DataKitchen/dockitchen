"""Claude Code PostToolUse hook (Chris, 2026-12-02): keep the Writer Library artifact current.

After every Bash call in this repo it rebuilds writer/library/ if a Writer document was created, edited or deleted
(cheap check), and, when the built page differs from the last published one, tells the Claude session to republish
it. It tells each session once per change, so it does not nag on every command.

Configured in .claude/settings.json. Run with the Writer venv (library.py imports Writer modules).
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent          # writer/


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
        print(f"writer library hook: {e}", file=sys.stderr)
        return 0
    if not library.PENDING.exists():
        return 0
    sig = library.PENDING.read_text().strip()
    session = event.get("session_id", "?")
    seen_f = library.OUT / ".notified.json"
    try:
        seen = json.loads(seen_f.read_text()) if seen_f.exists() else {}
    except ValueError:
        seen = {}
    if seen.get(session) == sig:
        return 0
    seen[session] = sig
    seen_f.write_text(json.dumps(dict(list(seen.items())[-50:])))
    url = json.loads((HERE / "library.json").read_text())["url"]
    msg = ("The Writer Library changed (a Writer document was created, edited or deleted) and the published page is "
           f"out of date. Republish it now: Artifact publish with url={url}, file_path=writer/library/index.html and "
           "files = the map in writer/library/files.json, its paths relative to the repo root (prefix the repo root for "
           "an absolute path; omit capabilities so they carry forward). Then run "
           "`writer/.venv/bin/python writer/library.py --published`. See writer/docs/library.md.")
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": msg}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
