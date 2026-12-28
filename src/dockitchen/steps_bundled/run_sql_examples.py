"""Bundled step `run-sql-examples`: run every fenced ```sql block against a SQLite database and append the result as a
```text block after it.

params.database: the database's path relative to the document's sources/ folder. It is opened read-only (mode=ro),
with `PRAGMA query_only=ON` (no write, not even a temp table) and an authorizer that refuses ATTACH and DETACH (which
could create and write another file) and any later `PRAGMA query_only`.
params.max_rows: how many result rows to show (default 10).
A query that fails becomes an error finding and its block is left as it was. A ```text block that already follows a
```sql block is replaced, so running the step again on its own output gives the same document.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from urllib.parse import quote

from dockitchen import step_api

MANIFEST = {
    "name": "run-sql-examples", "api_version": step_api.API_VERSION, "kind": "step",
    "description": "Run each sql code block against params.database (a SQLite file in sources/) and show the result.",
    "command": ["{python}", "-m", "dockitchen.steps_bundled.run_sql_examples"],
    "files": ["run_sql_examples.py"], "timeout": 120, "reproducible": True, "_path": __file__,
}

MARKER = re.compile(r"^<!--\s*p:\S+\s*-->$")


def _blocks(lines: list[str]):
    """(start, end) line indexes of each ```sql block: the opening fence and the closing fence."""
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if s.startswith("```") and s[3:].strip().lower() == "sql":
            j = i + 1
            while j < len(lines) and lines[j].strip() != "```":
                j += 1
            if j < len(lines):
                yield i, j
                i = j
        i += 1


def _result(cur: sqlite3.Cursor, max_rows: int) -> list[str]:
    if cur.description is None:
        return ["(no rows)"]
    cols = [d[0] for d in cur.description]
    rows = cur.fetchmany(max_rows + 1)
    out = [" | ".join(cols)]
    out += [" | ".join("NULL" if v is None else str(v) for v in r) for r in rows[:max_rows]]
    if not rows:
        out.append("(no rows)")
    elif len(rows) > max_rows:
        out.append(f"... (more rows not shown; first {max_rows})")
    return out


def _deny_attach(action, arg1, *_args):
    """No ATTACH or DETACH, and no turning query_only back off."""
    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_PRAGMA and str(arg1 or "").lower() == "query_only":
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def connect(path) -> sqlite3.Connection:
    """The database, read-only three ways: mode=ro, query_only, and no ATTACH or DETACH."""
    con = sqlite3.connect(f"file:{quote(Path(path).as_posix())}?mode=ro", uri=True)
    con.execute("PRAGMA query_only=ON")
    con.set_authorizer(_deny_attach)
    return con


def step(text: str, ctx: step_api.StepContext) -> str:
    name = ctx.params.get("database")
    if not name:
        raise step_api.Refused("run-sql-examples needs params.database (a file under the document's sources/)")
    path = ctx.sources.get(str(name))
    if path is None:
        raise step_api.Refused(f"params.database {name!r} is not a file under the document's sources/")
    max_rows = int(ctx.params.get("max_rows", 10))
    lines = text.split("\n")
    out: list[str] = []
    findings: list[dict] = []
    con = connect(path)
    try:
        pos = 0
        for start, end in _blocks(lines):
            query = "\n".join(lines[start + 1:end])
            first = next((ln.strip() for ln in query.split("\n") if ln.strip()), "")
            out += lines[pos:end + 1]
            pos = end + 1
            try:
                block = _result(con.execute(query), max_rows)
            except (sqlite3.Error, ValueError) as e:
                findings.append({"target": "document", "severity": "error", "quote": first,
                                 "issue": str(e), "suggestion": ""})
                continue
            nxt, marker = pos, None
            while nxt < len(lines) and (not lines[nxt].strip() or MARKER.match(lines[nxt].strip())):
                if lines[nxt].strip():
                    marker = lines[nxt]                 # the engine's id for the old result block: keep it
                nxt += 1
            if nxt < len(lines) and lines[nxt].strip() == "```text":        # a result from an earlier run
                close = nxt + 1
                while close < len(lines) and lines[close].strip() != "```":
                    close += 1
                pos = close + 1
            else:
                marker = None
            out += ["", *([marker] if marker else []), "```text", *block, "```"]
        out += lines[pos:]
    finally:
        con.close()
    for f in findings:
        ctx.log(f"{f['quote']}: {f['issue']}")
    if findings:
        ctx.review({"reviewer": MANIFEST["name"], "verdict": f"{len(findings)} query(ies) failed",
                    "findings": findings})
    return "\n".join(out)


if __name__ == "__main__":
    step_api.run(step)
