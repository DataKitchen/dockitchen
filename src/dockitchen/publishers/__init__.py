"""Pluggable publishers: the final step of a document build."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable


@dataclass
class PublishResult:
    target: str
    record: dict = field(default_factory=dict)


def require_site_repo(repo) -> None:
    """Website publishes write into the website repo (workspace `site_repo`); the message names its clone URL
    (workspace `site_repo_url`) when the workspace gives one."""
    from pathlib import Path
    from dockitchen.workspace import current
    if not (Path(repo) / "sites" / "main").is_dir():
        s = current()
        url = s.site_repo_url if s is not None else None
        clone = f"Clone it: git clone {url} " if url else ""
        raise ValueError(f"the website repo is not at {repo}. {clone}(or pass --set site_repo=<path>)")


def published_by_this_doc(doc_root, path) -> bool:
    """True when writing/<doc>/published.json says this document wrote `path` (Chris, 2026-12-01: republishing
    overwrites what this document published; it never takes over someone else's post with the same slug)."""
    import json
    from pathlib import Path
    f = Path(doc_root or ".") / "published.json"
    if not f.exists():
        return False
    try:
        recs = json.loads(f.read_text())
    except ValueError:
        return False
    def site_rel(p):     # compare the path inside the website repo, so a laptop record matches the server's clone
        s = str(p).replace("\\", "/")
        i = s.find("/sites/")
        return s[i:] if i >= 0 else str(Path(s).resolve())
    want = site_rel(path)
    return any(site_rel(r.get("path", "")) == want for r in recs.values() if isinstance(r, dict) and r.get("path"))


def get_publisher(name: str) -> Callable:
    from .answer_draft import answer_draft
    from .blog_draft import blog_draft
    publishers = {"blog_draft": blog_draft, "answer_draft": answer_draft}
    if name not in publishers:
        raise ValueError(f"unknown publisher: {name}")
    return publishers[name]
