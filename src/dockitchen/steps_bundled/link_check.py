"""Bundled step `link-check`: check every http(s) link in the document and report the broken ones as warnings.

params.timeout: seconds per request (default 10). params.ignore: a list of URL prefixes to skip.
Each link gets a HEAD request, and a GET when the server answers 405. A status of 400 or more, or any error, is a
broken link. The document is returned unchanged. Not reproducible: the web changes, so a rerun reuses the prior run
unless the inputs changed.
"""
from __future__ import annotations

import re
import urllib.error
import urllib.request

from dockitchen import step_api

MANIFEST = {
    "name": "link-check", "api_version": step_api.API_VERSION, "kind": "step",
    "description": "Check every http(s) link with HEAD (GET on 405); broken links become warnings. The text is unchanged.",
    "command": ["{python}", "-m", "dockitchen.steps_bundled.link_check"],
    "files": ["link_check.py"], "timeout": 600, "reproducible": False, "_path": __file__,
}

URL_RE = re.compile(r"https?://[^\s<>\"'`\[\]()]+(?:\([^\s<>\"'`\[\]()]*\)[^\s<>\"'`\[\]()]*)*")


def links(text: str) -> list[str]:
    seen: dict[str, None] = {}
    for m in URL_RE.finditer(text):
        seen.setdefault(m.group(0).rstrip(".,;:!?*_"), None)
    return list(seen)


def status(url: str, timeout: float) -> str | None:
    """None when the link is fine, else why it is not."""
    for method in ("HEAD", "GET"):
        # S310: only http(s) links (URL_RE)
        req = urllib.request.Request(url, method=method, headers={"User-Agent": "dockitchen-link-check"})  # noqa: S310
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (only http(s) links (URL_RE))
                code = r.status
        except urllib.error.HTTPError as e:
            code = e.code
        except (urllib.error.URLError, OSError, ValueError) as e:
            return f"{getattr(e, 'reason', e)}"
        if code == 405 and method == "HEAD":
            continue
        return f"HTTP {code}" if code >= 400 else None
    return None


def step(text: str, ctx: step_api.StepContext) -> str:
    timeout = float(ctx.params.get("timeout", 10))
    ignore = [str(p) for p in ctx.params.get("ignore") or []]
    findings = []
    checked = 0
    for url in links(text):
        if any(url.startswith(p) for p in ignore):
            continue
        checked += 1
        why = status(url, timeout)
        if why:
            findings.append({"target": "document", "severity": "warning", "quote": url,
                             "issue": f"broken link: {why}", "suggestion": ""})
    ctx.log(f"checked {checked} link(s), {len(findings)} broken")
    ctx.review({"reviewer": MANIFEST["name"], "verdict": "ok" if not findings else f"{len(findings)} broken",
                "findings": findings})
    return text


if __name__ == "__main__":
    step_api.run(step)
