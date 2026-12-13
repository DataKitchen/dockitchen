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
RESPONSES = [f"<text>{ANSWER}</text>"] * 14       # a draft is 6 calls with its review, a review round is 5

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


def check(clone: Path) -> str | None:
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
    if not any(s.get("action") == "apply-review" and s.get("from_review") == last for s in steps):
        return f"no apply-review step from the second review {last}"
    if not any((doc_dir / "build" / s["id"]).glob("runs/*/document.md") for s in steps if s.get("action") == "apply-review"):
        return "the apply-review step has no run"
    return None


def cost_line(stdout: str) -> str:
    try:
        r = json.loads(stdout)
    except ValueError:
        return "claude cost: unknown (output was not JSON)"
    if isinstance(r, list):
        r = next((x for x in reversed(r) if isinstance(x, dict) and x.get("type") == "result"), {})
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
                    "--allowedTools", "mcp__dockitchen__*", "--output-format", "json", "--max-turns", "40"],
                   cwd=clone)
        (tmp / "claude-output.json").write_text(proc.stdout, encoding="utf-8")
        problem = check(clone)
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
    try:
        r = json.loads(stdout)
        if isinstance(r, list):
            r = next((x for x in reversed(r) if isinstance(x, dict) and x.get("type") == "result"), {})
        return str(r.get("result", ""))[:600]
    except ValueError:
        return stdout[:300]


if __name__ == "__main__":
    sys.exit(main())
