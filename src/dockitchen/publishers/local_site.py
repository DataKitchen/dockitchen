"""The `local-site` destination (0.5.3): publish to the demo site on this computer.

It is the `website` destination with other defaults (`site_dir: site`, `section: posts`), plus a rebuild: after the
page is written, `site_cli.build(<root>/<site_dir>, <out>)` renders the whole site again into `<out>`, which is
`$DOCKITCHEN_SITE_OUT` (a laptop server sets it to `<state dir>/site`, the folder it serves at `/site/`), else
`<root>/.dockitchen/site-build`. The record gains `local: true` and, when `$DOCKITCHEN_PUBLIC_URL` is set (a laptop
server sets it to its own address), `url`: `<public url>/site/<section>/<slug>/`, and always `site_path`
(`/site/<section>/<slug>/`): a laptop's port can change between starts, so an address is shown from the port the
server has then (unpublish.page_address). `unpublish` hides the page as the
website destination does, then rebuilds, so the page leaves the served site. Never runs git."""
from __future__ import annotations

import os
import shutil
import threading
from pathlib import Path

from dockitchen.publishers.base import PublishResult

from .website import WebsiteDestination

ENV_OUT = "DOCKITCHEN_SITE_OUT"
ENV_PUBLIC = "DOCKITCHEN_PUBLIC_URL"
DEFAULTS = {"site_dir": "site", "section": "posts"}


def _with_defaults(settings: dict) -> dict:
    return {**DEFAULTS, **{k: v for k, v in (settings or {}).items() if v is not None}}


def site_out(root: Path) -> Path:
    """Where the demo site is built: `$DOCKITCHEN_SITE_OUT`, else `<root>/.dockitchen/site-build`."""
    env = os.environ.get(ENV_OUT)
    return Path(env) if env else Path(root) / ".dockitchen" / "site-build"


def rebuild_site(site: Path, out: Path) -> int:
    """Build `site` into `out` so a reader never sees a half-built or missing site and two builds never collide: under
    an exclusive lock (`<out>.lock`, beside it; portable.file_lock works on Windows too), build into a new folder beside
    `out`, then swap it in (rename the old one aside, rename the new one to `out`, remove the old). The number of pages;
    SiteError or OSError when it did not build (`out` is then left as it was)."""
    from dockitchen import portable
    from dockitchen.site_cli import build
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with portable.file_lock(out.parent / f".{out.name}.lock"):
        tag = f"{os.getpid()}-{threading.get_ident()}"
        new, old = out.parent / f".{out.name}.new-{tag}", out.parent / f".{out.name}.old-{tag}"
        for leftover in (new, old):
            shutil.rmtree(leftover, ignore_errors=True)
        try:
            pages = build(Path(site), new)
        except BaseException:
            shutil.rmtree(new, ignore_errors=True)
            raise
        if out.exists():
            os.replace(out, old)
        os.replace(new, out)
        shutil.rmtree(old, ignore_errors=True)
        return pages


class LocalSiteDestination(WebsiteDestination):
    name = "local-site"
    CONTRACT_SETTINGS = {"section": "posts"}

    def validate(self, settings: dict) -> list[str]:
        return super().validate(_with_defaults(settings))

    def preview(self, doc, settings: dict) -> str:
        return super().preview(doc, _with_defaults(settings))

    def page(self, doc, settings: dict):
        return super().page(doc, _with_defaults(settings))

    @staticmethod
    def _rebuild(settings: dict) -> None:
        """Render the site again into `site_out`; ValueError (plain words) when the build fails."""
        from dockitchen.site_cli import SiteError
        root, site = WebsiteDestination._site(settings)
        try:
            rebuild_site(site, site_out(root))
        except (SiteError, OSError) as e:
            raise ValueError(f"the page was written but your site did not build: {e}") from None

    def publish(self, doc, settings: dict, dry_run: bool = False) -> PublishResult:
        settings = _with_defaults(settings)
        if dry_run:
            return super().publish(doc, settings, dry_run=True)
        target = self._plan(doc, settings)[1]
        before = target.read_bytes() if target.is_file() else None
        result = super().publish(doc, settings)
        try:
            self._rebuild(settings)
        except ValueError as e:     # nothing is recorded, so the page goes back to what it was: no page live unrecorded
            if before is None:
                target.unlink(missing_ok=True)
            else:
                target.write_bytes(before)
            raise ValueError(f"your site did not build, so nothing was published: {str(e).split(': ', 1)[-1]}") \
                from None
        # `site_path` is the page's place on whichever port the laptop server has when the address is shown
        # (unpublish.page_address); `url` is the address it had at this publish
        record = {**result.record, "local": True, "site_path": f"/site/{settings['section']}/{result.record['slug']}/"}
        public = os.environ.get(ENV_PUBLIC, "").strip().rstrip("/")
        if public:
            record["url"] = public + record["site_path"]
        return PublishResult(target=self.name, record=record)

    def unpublish(self, doc, settings: dict, record: dict) -> PublishResult:
        settings = _with_defaults(settings)
        title = ""
        try:
            from dockitchen import workspace
            from dockitchen.site_cli import split_front
            rel = str(record.get("path") or "")
            page = workspace.settings().root.resolve() / rel
            if rel and page.is_file() and not page.is_symlink():
                title = str(split_front(page.read_bytes().decode("utf-8").replace("\r\n", "\n"), rel)[0].get("title")
                            or "")
        except Exception:  # noqa: BLE001 - only for the line that names it; the parent reports a real problem
            title = ""
        result = super().unpublish(doc, settings, record)
        try:
            self._rebuild(settings)
        except ValueError as e:
            raise ValueError(f"the page is marked as a draft, but your site did not build, so it may still show "
                             f"({str(e).split(': ', 1)[-1]}). Unpublish again once the site builds: it is safe to "
                             f"repeat") from None
        return PublishResult(target=self.name, record={**result.record, "local": True,
                                                       **({"title": title} if title else {})})


DESTINATION = LocalSiteDestination
