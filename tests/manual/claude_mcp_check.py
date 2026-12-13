"""A scripted check that Claude Code can drive DocKitchen over MCP. Run by hand; pytest does not collect it.

    python tests/manual/claude_mcp_check.py [--example PATH] [--keep]

It clones the example-site workspace (default `../example-site`) into a temporary folder, points Claude Code at
`dockitchen mcp` there (the fake backend: no DocKitchen model call), and asks it to create a document, draft it,
wait for the job, run a review round and apply the first two points of that review. Then it reads the clone's files
and prints PASS or `FAIL: <what is missing>` and Claude Code's cost line. The one real model use is Claude Code's own,
on the logged-in `claude` account. Exit 0 on PASS, 1 on FAIL.

The fake backend answers from a JSON list, and each `dockitchen` process starts that list from the top. The file
therefore holds one answer that serves every call: a short answer page that also carries numbered review points and
an `## Apply` list, so it reads as a draft, as a reviewer's points, as the meta-reviewer's picks and as an apply.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

DOC = "mcp-check"
ANSWER = (
    "# What does Larder check?\n\n"
    "## Answer\n\n"
    "Larder checks every data file against the rules you write before the file loads. It runs the same rules on "
    "every file in every run, so a broken column, a missing key or a late arrival is caught before anyone reads the "
    "numbers. Each check is a plain rule that you can read, review and change in one place.\n\n"
    "## Apply\n\n"
    "1. Name Larder in the first words of the Answer.\n"
    "2. Say which rules run by default.\n"
    "3. Add the command that runs the checks.\n\n"
    "## FAQ\n\n"
    "### Does Larder change my files?\n\nNo. It reads them and reports.\n\n"
    "### Can I add my own rule?\n\nYes. A rule is a short file in the rules folder.\n\n"
    "### Where do I see the result?\n\nIn the run report that Larder writes after each run.\n")
# Why one answer, repeated: the fake backend reads this list from the top in every `dockitchen` process, and the MCP
# server starts one process per job, so a list "sized" for the whole run cannot work. A draft also runs its own review
# round, the meta-review and an apply (6 calls) and a review round runs 5, so the same text must fit every slot.
# ANSWER is a draft, numbered review points and an `## Apply` list (the meta-reviewer's picks) at once.
RESPONSES = [f"<text>{ANSWER}</text>"] * 14

PROMPT = f"""Use only the dockitchen tools. Do these steps in order and do not skip any.
1. Create a document named {DOC} from the template answer-page with new_document. Inputs: question = "What does
   Larder check?", reader = "a data engineer who runs Larder in CI", brief = "Say which checks Larder runs and how to
   run them.", facts = "Larder checks data files against rules before they load.".
2. Draft it with the draft tool (instruction: "Draft the answer page."). It starts a job: poll job_status until the
   job is not running, then read job_result.
3. Run one more review round with the review tool. Wait for its job the same way and read job_result.
4. Read the review round's points, then apply the first two points of that review with apply_points (review_step is
   the review step's id from step 3). Wait for that job too.
5. Report the step id of the draft, of the review round and of the apply step."""


def run(cmd, **kw):
    return subprocess.run(cmd, text=True, encoding="utf-8", capture_output=True, **kw)


def steps_of(doc_dir: Path) -> list[dict]:
    out = []
    for f in sorted((doc_dir / "recipe" / "steps").glob("*.md")):
        text = f.read_text(encoding="utf-8")
        if text.startswith("---\n"):
            out.append(yaml.safe_load(text.split("---\n", 2)[1]) or {})
    return sorted(out, key=lambda s: str(s.get("id")))


def tool_calls(stdout: str) -> dict[str, list[bool]]:
    """Tool name -> for each call, whether it succeeded, read from claude's stream-json output."""
    names: dict[str, str] = {}
    results: dict[str, bool] = {}
    for line in stdout.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        msg = ev.get("message") if isinstance(ev, dict) else None
        content = msg.get("content") if isinstance(msg, dict) else None
        for part in content if isinstance(content, list) else []:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "tool_use":
                names[part["id"]] = part.get("name", "")
            elif part.get("type") == "tool_result":
                results[part.get("tool_use_id", "")] = not part.get("is_error")
    out: dict[str, list[bool]] = {}
    for tid, name in names.items():
        out.setdefault(name, []).append(results.get(tid, False))
    return out


def results_text(stdout: str) -> str:
    """The text of every tool result in claude's stream-json output."""
    out = []
    for line in stdout.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        msg = ev.get("message") if isinstance(ev, dict) else None
        for part in (msg.get("content") if isinstance(msg, dict) else None) or []:
            if isinstance(part, dict) and part.get("type") == "tool_result":
                out.append(json.dumps(part.get("content", "")))
    return "\n".join(out)


def check(clone: Path, stdout: str = "") -> str | None:
    """None when the document is as the prompt asked; else what is missing."""
    doc_dir = clone / "docs" / DOC
    if not doc_dir.is_dir():
        return f"document {DOC} was not created"
    steps = steps_of(doc_dir)
    if not any(s.get("action") == "draft" for s in steps):
        return "no draft step"
    reviews = [s for s in steps if s.get("action") == "review" and s.get("scope") == "document"]
    if len(reviews) < 2:
        return f"{len(reviews)} document review step(s), expected 2 (the draft's own review and the one it asked for)"
    last = reviews[-1]["id"]
    if not any(ok for ok in tool_calls(stdout).get("mcp__dockitchen__apply_points", [])):
        return "claude made no successful apply_points call"
    # the meta-review's own auto-apply carries `meta_review` in its step; the agent's apply_points step does not
    mine = [s for s in steps if s.get("action") == "apply-review" and s.get("from_review") == last
            and "meta_review" not in s]
    if not mine:
        return f"no apply-review step from the second review {last} made by apply_points (only the meta-review's)"
    if not any(list((doc_dir / "build" / s["id"]).glob("runs/*/document.md")) for s in mine):
        return "the apply_points step has no run"
    if not any(s["id"] in results_text(stdout) for s in mine):
        return "the apply_points step id is not in claude's tool results"
    return None


def cost_line(stdout: str) -> str:
    r = _result(stdout)
    return (f"claude cost: ${r.get('total_cost_usd', 'unknown')}, {r.get('num_turns', '?')} turns, "
            f"{(r.get('duration_ms') or 0) / 1000:.0f}s")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--example", default=str(Path(__file__).resolve().parents[3] / "example-site"),
                    help="the example-site checkout to clone (default ../example-site)")
    ap.add_argument("--keep", action="store_true", help="keep the temporary folder and print its path")
    a = ap.parse_args(argv)
    if not shutil.which("claude"):
        print("FAIL: the `claude` command is not on PATH")
        return 1
    tmp = Path(tempfile.mkdtemp(prefix="dockitchen-mcp-check-"))
    try:
        clone = tmp / "example-site"
        done = run(["git", "clone", "-q", a.example, str(clone)])
        if done.returncode:
            print(f"FAIL: cannot clone {a.example}: {done.stderr.strip()}")
            return 1
        responses = tmp / "responses.json"
        responses.write_text(json.dumps(RESPONSES), encoding="utf-8")
        config = tmp / "mcp.json"
        config.write_text(json.dumps({"mcpServers": {"dockitchen": {
            "command": sys.executable, "args": ["-m", "dockitchen", "mcp"],
            "env": {"WRITER_BACKEND": "fake", "WRITER_FAKE_RESPONSES": str(responses), "DOCKITCHEN_USER": "labs"}}}}),
            encoding="utf-8")
        proc = run(["claude", "-p", PROMPT, "--mcp-config", str(config), "--strict-mcp-config",
                    "--allowedTools", "mcp__dockitchen__*", "--output-format", "stream-json", "--verbose", "--max-turns", "40"],
                   cwd=clone)
        (tmp / "claude-output.jsonl").write_text(proc.stdout, encoding="utf-8")
        problem = check(clone, proc.stdout)
        if problem is None and proc.returncode:
            problem = f"claude exited {proc.returncode}: {proc.stderr.strip()[:300]}"
        print("PASS" if problem is None else f"FAIL: {problem}")
        print(cost_line(proc.stdout))
        if problem:
            print(f"claude said: {_said(proc.stdout)}")
        if a.keep:
            print(f"kept: {tmp}")
        return 0 if problem is None else 1
    finally:
        if not a.keep:
            shutil.rmtree(tmp, ignore_errors=True)


def _said(stdout: str) -> str:
    return str(_result(stdout).get("result", ""))[:600]


def _result(stdout: str) -> dict:
    """The final `result` event of claude's stream-json output ({} when there is none)."""
    for line in reversed(stdout.splitlines()):
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("type") == "result":
            return ev
    return {}


if __name__ == "__main__":
    sys.exit(main())
