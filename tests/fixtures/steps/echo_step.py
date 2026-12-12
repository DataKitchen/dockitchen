"""A test step for the subprocess protocol (tests/test_step_protocol.py). `params.mode` picks a misbehaviour."""
import os
import sys
import time
from pathlib import Path

from dockitchen import step_api


def upper(doc: str) -> str:
    return "\n".join(line if line.startswith("<!--") else line.upper() for line in doc.split("\n"))


def run(doc: str, ctx: step_api.StepContext) -> str:
    mode = ctx.params.get("mode", "ok")
    if mode == "junk":
        print("junk mode writes to stdout", file=sys.stderr)
        sys.stderr.flush()
        sys.__stdout__.write("this is not json\n")
        sys.__stdout__.flush()
        time.sleep(30)
    if mode == "exit":
        print("about to exit with code 3", file=sys.stderr)
        sys.exit(3)
    if mode == "hang":
        print("hanging", file=sys.stderr)
        time.sleep(60)
    if mode == "secrets":
        ctx.log(f"ECHO_TOKEN={ctx.secret('ECHO_TOKEN')}")
        ctx.log(f"OTHER_TOKEN={os.environ.get('OTHER_TOKEN', 'unset')}")
        ctx.log(f"ANTHROPIC_API_KEY={os.environ.get('ANTHROPIC_API_KEY', 'unset')}")
        try:
            ctx.secret("OTHER_TOKEN")
        except KeyError as e:
            ctx.log(f"refused: {e}")
        return doc
    if mode == "twice":
        first = ctx.model("You echo.", "First.", role="writer")
        second = ctx.model("You echo.", "Second.", role="writer")
        return doc.rstrip("\n") + f"\n\n{first} then {second}.\n"
    print("a stray print goes to stderr")
    ctx.log("echo: starting")
    answer = ctx.model("You echo.", "Say hi.", role="writer")
    ctx.log(f"model said: {answer}")
    Path(ctx.run_dir, "echo.txt").write_text("made by echo\n")
    ctx.add_asset("echo.txt")
    ctx.review({"reviewer": "echo", "verdict": "fine", "findings": [
        {"target": "p1", "severity": "low", "quote": "CSV", "issue": "shouting", "suggestion": "whisper"}]})
    ctx.variant("short", upper(doc).split("\n\n")[0] + "\n")
    return upper(doc)


if __name__ == "__main__":
    step_api.run(run)
