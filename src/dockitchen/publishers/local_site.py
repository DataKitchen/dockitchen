"""The `local-site` destination (0.5.3): publish to the demo site on this computer.

It is the `website` destination with other defaults (`site_dir: site`, `section: posts`), plus a rebuild: after the
page is written, `site_cli.build(<root>/<site_dir>, <out>)` renders the whole site again into `<out>`, which is
`$DOCKITCHEN_SITE_OUT` (a laptop server sets it to `<state dir>/site`, the folder it serves at `/site/`), else
`<root>/.dockitchen/site-build`. The record gains `local: true` and, when `$DOCKITCHEN_PUBLIC_URL` is set (a laptop
server sets it to its own address), `url`: `<public url>/site/<section>/<slug>/`. `unpublish` hides the page as the
website destination does, then rebuilds, so the page leaves the served site. Never runs git."""
from __future__ import annotations

import os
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
        from dockitchen.site_cli import SiteError, build
        root, site = WebsiteDestination._site(settings)
        try:
            build(site, site_out(root))
        except (SiteError, OSError) as e:
            raise ValueError(f"the page was written but your site did not build: {e}") from None

    def publish(self, doc, settings: dict, dry_run: bool = False) -> PublishResult:
        settings = _with_defaults(settings)
        result = super().publish(doc, settings, dry_run=dry_run)
        if dry_run:
            return result
        self._rebuild(settings)
        record = {**result.record, "local": True}
        public = os.environ.get(ENV_PUBLIC, "").strip().rstrip("/")
        if public:
            record["url"] = f"{public}/site/{settings['section']}/{record['slug']}/"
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
        self._rebuild(settings)
        return PublishResult(target=self.name, record={**result.record, "local": True,
                                                       **({"title": title} if title else {})})


DESTINATION = LocalSiteDestination
