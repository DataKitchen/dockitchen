"""A test step for Task 5 (tests/test_plugin_images.py). `params.mode`: exe (print sys.executable into the document),
image (save img-x.png and reference it), calls (make `params.calls` model calls and write each answer or error),
anything else (leave the document alone)."""
import sys
from pathlib import Path

from dockitchen import step_api

PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082")


def run(doc: str, ctx: step_api.StepContext) -> str:
    mode = ctx.params.get("mode", "exe")
    if mode == "exe":
        return doc.rstrip("\n") + f"\n\nINTERPRETER {sys.executable} END\n"
    if mode == "acme":
        try:
            import acmepkg  # noqa: F401
            seen = "ACMEPKG visible"
        except ImportError:
            seen = "ACMEPKG hidden"
        return doc.rstrip("\n") + f"\n\n{seen} {step_api.__name__}\n"
    if mode == "assets":
        Path(ctx.run_dir, "notes.txt").write_text("not an image\n")
        ctx.add_asset("notes.txt")
        return doc.rstrip("\n") + "\n\n![Y](elsewhere.png)\n"
    if mode == "image":
        Path(ctx.run_dir, "img-x.png").write_bytes(PNG)
        ctx.add_asset("img-x.png")
        return doc.rstrip("\n") + "\n\n![X](img-x.png)\n"
    if mode == "calls":
        lines = []
        for i in range(int(ctx.params.get("calls", 1))):
            try:
                lines.append(f"CALL {i + 1}: {ctx.model('system', f'call {i + 1}')}")
            except step_api.ModelCallError as e:
                lines.append(f"CALL {i + 1} REFUSED: {e}")
        return doc.rstrip("\n") + "\n\n" + "\n\n".join(lines) + "\n"
    return doc


if __name__ == "__main__":
    step_api.run(run)
