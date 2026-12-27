import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from dockitchen import portable

from .content import content_dir, content_dirs, find, listing
from .store import sha

_KINDS = {"writers": "writer", "reviewers": "reviewer", "illustrators": "illustrator",
          "rubrics": "rubric", "judges": "judge"}


@dataclass(frozen=True)
class Persona:
    ref: str
    kind: str
    text: str
    hash: str
    check_script: Path | None
    # A reviewer whose file starts with a `sees-images: true` line is given read-only
    # access to the document's image files during a review (design review).
    sees_images: bool = False
    # A reviewer whose header lines hold `web: true` may search and read the public web (a fact checker). Nothing else.
    web: bool = False
    # A reviewer whose file starts with `engine: <name>` runs that engine module instead of a model (`sapling`).
    engine: str = ""
    # A reviewer whose header lines hold `model: <string>` (`anthropic:claude-sonnet-5-5`) is called with that model.
    model: str = ""
    # The pack it comes from (`seo` for `seo:reviewers/seo-editor`), "" for a built-in or workspace persona. A pack
    # persona never reads the web or picks its model, and its output is marked untrusted (packs/check.py).
    pack: str = ""

    @property
    def name(self) -> str:
        """The short name a review's file and its points carry: `skeptic`, or `seo.seo-editor` for a pack's."""
        from dockitchen.packs.names import short
        return short(self.ref)


def writer_skill(ref: str) -> Path:
    """The SKILL.md of the writer `writers/<name>`. Each personas layer in Settings.layers order: its
    personas/writers/<name>/SKILL.md, then the skills/<name>/SKILL.md beside it (an Agent Skills folder is a voice
    too), but only when that layer's personas/ folder exists: a skills/ folder with no personas/ beside it (a
    workspace root holding the owner's own Claude skills) is not a voice. Nothing found: the missing personas path,
    so errors name it. check.py and references/ come from the folder holding the SKILL.md."""
    from dockitchen.packs.names import split
    if split(ref)[0]:                    # a pack's voice: its folder in the snapshot or the installed pack only
        return find("personas", f"{ref}/SKILL.md")
    name = ref.split("/", 1)[1] if "/" in ref else ref
    for d in content_dirs("personas"):
        for p in (d / ref / "SKILL.md", *_skills_dirs(d, name)):
            if p.is_file():
                return p
    return find("personas", f"{ref}/SKILL.md")


def _skills_dirs(personas: Path, name: str) -> tuple[Path, ...]:
    """The skills/<name>/SKILL.md that counts as a voice for this personas layer: none unless personas/ exists."""
    return (personas.parent / "skills" / name / "SKILL.md",) if personas.is_dir() else ()


def writer_skills() -> dict[str, Path]:
    """{"writers/<name>": SKILL.md} for every writer voice in any layer, resolved as writer_skill does."""
    names = {p.parent.name for p in listing("personas", "writers/*/SKILL.md")}
    for d in content_dirs("personas"):
        if d.is_dir():                   # skills/ beside a personas/ folder only (see writer_skill)
            names |= {p.parent.name for p in (d.parent / "skills").glob("*/SKILL.md")}
    return {f"writers/{n}": writer_skill(f"writers/{n}") for n in sorted(names)}


def load_persona(ref: str) -> Persona:
    from dockitchen.packs.check import ENGINES
    from dockitchen.packs.names import split
    pack, rest = split(ref)
    group = rest.split("/", 1)[0]
    if group not in _KINDS or "/" not in rest:
        raise FileNotFoundError(f"unknown persona ref {ref!r} under {content_dir('personas')}")
    kind = _KINDS[group]
    check_script = None
    if kind == "writer":          # a folder: SKILL.md, references/ and check.py all from the layer holding SKILL.md
        skill = writer_skill(ref)
        folder = skill.parent
        if not skill.is_file():
            raise FileNotFoundError(f"persona not found: {skill}")
        text = skill.read_text()
        for rel in _voice_references():    # the workspace's reference files, in order; a missing one is skipped
            ref_file = folder / rel
            if ref_file.is_file():
                text += f"\n\n# {rel}\n" + ref_file.read_text()
        check = folder / "check.py"
        check_script = check if check.is_file() else None
    else:
        path = find("personas", f"{ref}.md")
        if not path.is_file():
            raise FileNotFoundError(f"persona not found: {path}")
        text = path.read_text()
    head = _header(text) if kind == "reviewer" else {}
    if pack:                             # the allowlist: no web, no model, a built-in engine, no check.py
        head = {k: v for k, v in head.items() if k not in ("web", "model")}
        if head.get("engine", "").lower() not in ("", *ENGINES):
            raise FileNotFoundError(f"persona {ref}: engine {head['engine']!r} is not a built-in engine")
        check_script = None
    return Persona(ref=ref, kind=kind, text=text, hash=sha(text), check_script=check_script,
                   sees_images=head.get("sees-images", "").lower() == "true",
                   web=head.get("web", "").lower() == "true", engine=head.get("engine", "").lower(),
                   model=head.get("model", ""), pack=pack or "")


def _voice_references() -> tuple[str, ...]:
    """The workspace's `voice_references`: files in a writer voice's folder appended to its text (none outside one)."""
    from dockitchen.workspace import current
    s = current()
    return s.voice_references if s is not None else ()


_HEADER_KEYS = ("sees-images", "web", "engine", "model")


def _header(text: str) -> dict[str, str]:
    """A reviewer file's header: the `sees-images:`, `web:`, `engine:` and `model:` lines it starts with, in any order."""
    out: dict[str, str] = {}
    for line in text.lstrip().splitlines():
        key, sep, value = line.partition(":")
        if not sep or key.strip().lower() not in _HEADER_KEYS:
            break
        out.setdefault(key.strip().lower(), value.strip())
    return out


def qualify(name: str, group: str = "reviewers") -> str:
    """A persona ref from a name in a list: `skeptic` -> `reviewers/skeptic`, `seo:seo-editor` ->
    `seo:reviewers/seo-editor`."""
    from dockitchen.packs.names import qualify as q
    return q(name, group)


def engine_of(name: str, doc: str | None = None) -> str:
    """The engine of a reviewer by name ("" for a model reviewer or an unknown name). `doc`: a pack reviewer is read
    from that document's snapshot first (packs.reading), so a cost or a replay check never depends on the installed
    pack."""
    if doc is not None:
        from dockitchen import packs
        with packs.reading(doc):
            return engine_of(name)
    try:
        return load_persona(qualify(name, "reviewers")).engine
    except FileNotFoundError:
        return ""


CHECK_TIMEOUT = 120          # seconds a voice's check.py may run; longer is a failed check, never a hang
TIMED_OUT = "check.py timed out after"


def run_check(persona: Persona, text: str) -> tuple[bool, str]:
    """(passed, the script's output). A check.py that runs past CHECK_TIMEOUT is killed and fails with the report
    "check.py timed out after <N> s"."""
    if persona.check_script is None:
        return True, "no check script"
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "text.md"
        f.write_text(text)
        proc = portable.popen_group([sys.executable, str(persona.check_script), str(f)],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            out, err = proc.communicate(timeout=CHECK_TIMEOUT)
        except subprocess.TimeoutExpired:
            portable.kill_group(proc)       # check.py and everything it started, so nothing holds the pipes
            try:
                proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            return False, f"{TIMED_OUT} {CHECK_TIMEOUT} s"
    return proc.returncode == 0, out + err
