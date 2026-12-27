"""A sample image maker: a grey placeholder PNG, made with the standard library, placed after or instead of the
target paragraph. It stands in for an image service (Gemini and the like): the same protocol, no model call."""
import re
import struct
import zlib
from pathlib import Path

from dockitchen import step_api

WIDTH, HEIGHT = 240, 135


def png(width: int, height: int, grey: int = 200) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    rows = b"".join(b"\x00" + bytes([grey]) * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def run(doc: str, ctx: step_api.StepContext) -> str:
    Path(ctx.run_dir, "placeholder.png").write_bytes(png(WIDTH, HEIGHT))
    ctx.add_asset("placeholder.png")
    alt = " ".join((ctx.note or "A placeholder picture").split())[:120]
    image = f"![{alt}](placeholder.png)"
    target = ctx.target or ""
    marker = f"<!-- p:{target} -->"
    blocks = doc.split("\n\n")
    for i, block in enumerate(blocks):
        if block.startswith(marker) or re.match(rf"<!-- [a-z]+:{re.escape(target)} -->", block):
            if ctx.params.get("where") == "replace":
                blocks[i] = image
            else:
                blocks.insert(i + 1, image)
            return "\n\n".join(blocks)
    return doc.rstrip("\n") + f"\n\n{image}\n"


if __name__ == "__main__":
    step_api.run(run)
