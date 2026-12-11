import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .content import content_dir, find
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
    # A reviewer whose file starts with `engine: <name>` runs that engine module instead of a model (`sapling`).
    engine: str = ""


def load_persona(ref: str) -> Persona:
    group = ref.split("/", 1)[0]
    if group not in _KINDS or "/" not in ref:
        raise FileNotFoundError(f"unknown persona ref {ref!r} under {content_dir('personas')}")
    kind = _KINDS[group]
    check_script = None
    if kind == "writer":          # a folder: SKILL.md, references/ and check.py all from the layer holding SKILL.md
        skill = find("personas", f"{ref}/SKILL.md")
        folder = skill.parent
        if not skill.is_file():
            raise FileNotFoundError(f"persona not found: {skill}")
        text = skill.read_text()
        stories = folder / "references" / "true-stories.md"
        if stories.is_file():
            text += "\n\n# references/true-stories.md\n" + stories.read_text()
        check = folder / "check.py"
        check_script = check if check.is_file() else None
    else:
        path = find("personas", f"{ref}.md")
        if not path.is_file():
            raise FileNotFoundError(f"persona not found: {path}")
        text = path.read_text()
    sees_images = kind == "reviewer" and text.lstrip().lower().startswith("sees-images: true")
    engine = ""
    if kind == "reviewer" and text.lstrip().lower().startswith("engine:"):
        engine = text.lstrip().splitlines()[0].split(":", 1)[1].strip().lower()
    return Persona(ref=ref, kind=kind, text=text, hash=sha(text), check_script=check_script,
                   sees_images=sees_images, engine=engine)


def engine_of(name: str) -> str:
    """The engine of a reviewer by name ("" for a model reviewer or an unknown name)."""
    try:
        return load_persona(name if "/" in name else f"reviewers/{name}").engine
    except FileNotFoundError:
        return ""


def run_check(persona: Persona, text: str) -> tuple[bool, str]:
    if persona.check_script is None:
        return True, "no check script"
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "text.md"
        f.write_text(text)
        r = subprocess.run(["python3", str(persona.check_script), str(f)],
                           capture_output=True, text=True)
    return r.returncode == 0, r.stdout + r.stderr
