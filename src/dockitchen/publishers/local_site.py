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
import time
from pathlib import Path
from typing import Callable, TypeVar

from dockitchen.publishers.base import PublishResult

from .website import WebsiteDestination

ENV_OUT = "DOCKITCHEN_SITE_OUT"
ENV_PUBLIC = "DOCKITCHEN_PUBLIC_URL"
DEFAULTS = {"site_dir": "site", "section": "posts"}
T = TypeVar("T")


def _with_defaults(settings: dict) -> dict:
    return {**DEFAULTS, **{k: v for k, v in (settings or {}).items() if v is not None}}


def site_out(root: Path) -> Path:
    """Where the demo site is built: `$DOCKITCHEN_SITE_OUT`, else `<root>/.dockitchen/site-build`."""
    env = os.environ.get(ENV_OUT)
    return Path(env) if env else Path(root) / ".dockitchen" / "site-build"


# A rename refused with PermissionError (Windows: a file in the folder is open, if only for a moment by a preview
# request) is tried again this many times, this far apart (about two seconds in all): often and soon, so it lands in
# the gaps between readers' short opens.
RENAME_TRIES = 40
RENAME_WAIT_S = 0.05


def _rename(src: Path, dst: Path) -> None:
    for attempt in range(RENAME_TRIES):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == RENAME_TRIES - 1:
                raise
            time.sleep(RENAME_WAIT_S)


def swapping(out: Path) -> bool:
    """Is a rebuild of `out` half way through its swap (an `.<name>.old-*` folder beside it)?"""
    out = Path(out)
    return any(out.parent.glob(f".{out.name}.old-*")) if out.parent.is_dir() else False


def swap_in(out: Path, make: Callable[[Path], T]) -> T:
    """Build a folder with `make(new)` and put it in place at `out`, so a reader never sees a half-built folder, two
    builds never collide and `out` is never left missing. Under an exclusive lock (`.<name>.lock` beside it;
    portable.file_lock works on Windows too, and between threads of one process): remove any `.<name>.new-*` /
    `.<name>.old-*` a build before left (under the lock every one is stale), have `make` build into a new folder beside
    `out`, then swap it in: rename `out` aside to `old`, rename `new` to `out` (each rename tried again for about a
    second on PermissionError), and remove `old` (one that cannot be removed now goes at the next build). When the
    second rename fails, `old` goes back to `out` and `new` is removed. A reader that looks during the two renames sees
    `swapping(out)` and looks again (server.web._site_file). What `make` returned; whatever `make` raised, or OSError
    (said plainly) when the new folder could not be swapped in, and `out` is then as it was."""
    from dockitchen import portable
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with portable.file_lock(out.parent / f".{out.name}.lock"):
        for stale in [*out.parent.glob(f".{out.name}.new-*"), *out.parent.glob(f".{out.name}.old-*")]:
            shutil.rmtree(stale, ignore_errors=True)
        tag = f"{os.getpid()}-{threading.get_ident()}"
        new, old = out.parent / f".{out.name}.new-{tag}", out.parent / f".{out.name}.old-{tag}"
        moved = False
        try:
            made = make(new)
            if out.exists():
                try:
                    _rename(out, old)
                except OSError as e:
                    raise OSError(f"the new site could not replace the old one in {out} ({e.strerror or e}); "
                                  f"the old one is still there") from None
                moved = True
            try:
                _rename(new, out)
            except OSError as e:
                if moved:
                    _rename(old, out)
                    moved = False
                raise OSError(f"the new site could not be put in place in {out} ({e.strerror or e}); "
                              f"the old one is still there") from None
        except BaseException:
            if moved and not out.exists():      # never leave the site missing
                _rename(old, out)
            shutil.rmtree(new, ignore_errors=True)
            raise
        shutil.rmtree(old, ignore_errors=True)
        return made


def rebuild_site(site: Path, out: Path) -> int:
    """Build `site` into `out` with `swap_in` (locked, built beside `out`, swapped in). The number of pages; SiteError
    or OSError (said plainly) when it did not build or could not be swapped in, and `out` is then as it was."""
    from dockitchen.site_cli import build
    return swap_in(out, lambda new: build(Path(site), new))


class LocalSiteDestination(WebsiteDestination):
    name = "local-site"
    CONTRACT_SETTINGS = {"section": "posts"}

    def validate(self, settings: dict) -> list[str]:
        return super().validate(_with_defaults(settings))

    def preview(self, doc, settings: dict) -> str:
        return super().preview(doc, _with_defaults(settings))

    def live_page(self, doc, settings: dict) -> str | None:
        return super().live_page(doc, _with_defaults(settings))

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
        if public and not result.record.get("draft"):          # a draft is not on the site: it has no address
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
