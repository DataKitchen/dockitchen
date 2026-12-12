"""The `file` destination: write the document to a file inside the workspace.

Settings: `path` (a template with `{slug}`, relative to the workspace root; a path that leaves the root is refused),
`format` (`markdown`, the default, or `html`), `slug` (default: from the title). The record is `{path}`, relative to
the workspace root, so a republish may overwrite only what this document wrote. A path through a symlink is refused."""
from __future__ import annotations

from pathlib import Path

from .base import PublishResult, html_of, markdown_of, slug_of

FORMATS = ("markdown", "html")


class FileDestination:
    name = "file"
    CONTRACT_SETTINGS = {"path": "out/{slug}.md"}

    def validate(self, settings: dict) -> list[str]:
        problems = []
        path = settings.get("path")
        if not isinstance(path, str) or not path.strip():
            problems.append("file needs path: a file path, with {slug} where the document's slug goes")
        else:
            try:
                self._target(path, "slug")
            except ValueError as e:
                problems.append(str(e))
        if settings.get("format", "markdown") not in FORMATS:
            problems.append(f"file format must be one of {', '.join(FORMATS)}, got {settings.get('format')!r}")
        return problems

    @staticmethod
    def _root() -> Path:
        from dockitchen import workspace
        try:
            return workspace.settings().root
        except workspace.WorkspaceError as e:
            raise ValueError(f"file needs a workspace to write into: {e}") from None

    def _target(self, template: str, slug: str) -> tuple[Path, Path]:
        """(workspace root, resolved target); ValueError when the target is outside the root, or when it or a folder
        on its way is a symlink (writing through one would change a file this document never wrote)."""
        try:
            rel = template.format(slug=slug)
        except (KeyError, IndexError, ValueError):
            raise ValueError(f"file path {template!r}: the only placeholder is {{slug}}") from None
        root = self._root().resolve()
        target = (root / rel).resolve()
        if not target.is_relative_to(root) or target == root:
            raise ValueError(f"file path {rel!r} must stay inside the workspace ({root})")
        here = root
        for part in Path(rel).parts:
            here = here / part
            if here.is_symlink():
                raise ValueError(f"file path {rel!r} goes through the symlink {here.relative_to(root).as_posix()}; "
                                 f"the file destination never writes through a symlink")
        return root, target

    def preview(self, doc, settings: dict) -> str:
        problems = self.validate(settings)
        if problems:
            raise ValueError("; ".join(problems))
        root, target = self._target(settings["path"], slug_of(doc, settings))
        fmt = settings.get("format", "markdown")
        return f"would write the document as {fmt} to {target.relative_to(root).as_posix()}"

    def publish(self, doc, settings: dict, dry_run: bool = False) -> PublishResult:
        problems = self.validate(settings)
        if problems:
            raise ValueError("; ".join(problems))
        root, target = self._target(settings["path"], slug_of(doc, settings))
        rel = target.relative_to(root).as_posix()
        if dry_run:
            return PublishResult(target="(dry run)", record={"path": rel})
        text = html_of(doc) if settings.get("format", "markdown") == "html" else markdown_of(doc)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        return PublishResult(target="file", record={"path": rel})


DESTINATION = FileDestination
