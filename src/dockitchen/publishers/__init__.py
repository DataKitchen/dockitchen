"""Pluggable publishers: the final step of a document build."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable


@dataclass
class PublishResult:
    target: str
    record: dict = field(default_factory=dict)


SITE_REPO_URL = "git@gitlab.com:dkinternal/datakitchen-website.git"


def require_site_repo(repo) -> None:
    """Website publishes write into the DataKitchen website repo, cloned next to sales-and-marketing (Chris, 2026-12-01)."""
    from pathlib import Path
    if not (Path(repo) / "sites" / "main").is_dir():
        raise ValueError(f"the DataKitchen website repo is not at {repo}. Clone it next to sales-and-marketing: "
                         f"git clone {SITE_REPO_URL} (or pass --set site_repo=<path>)")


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
