"""A test image maker for the app's Make image route (tests/app/test_image_routes.py, 2026-12-14): saves a 1x1 PNG
and puts it after the target paragraph (or at the end), its alt text the step's description."""
from pathlib import Path

from dockitchen import step_api

PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082")


def run(doc: str, ctx: step_api.StepContext) -> str:
    Path(ctx.run_dir, "figure.png").write_bytes(PNG)
    ctx.add_asset("figure.png")
    alt = " ".join(ctx.note.split()) or "figure"
    if "image_style" in ctx.params:     # a maker setting's params (0.2.11) reach ctx.params; tests read them in the alt
        alt += f" [style: {ctx.params['image_style']}]"
    return doc.rstrip("\n") + f"\n\n![{alt}](figure.png)\n"


if __name__ == "__main__":
    step_api.run(run)
