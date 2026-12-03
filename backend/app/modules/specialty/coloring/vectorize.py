"""Raster line art to SVG, in pure Python (Pillow + numpy, no new dependencies).

The tracer follows the boundaries of the ink (dark) regions of a binarised
image, the way potrace's first stage does, and writes each boundary loop as a
closed SVG path filled black with the even-odd rule. Lines therefore keep
their drawn thickness, enclosed white areas stay white (they are holes), and
the result prints crisply at any size.

Steps:

1. Greyscale, then downscale so the longest side is at most ``max_side``
   pixels (tracing cost grows with the boundary length). The SVG ``viewBox``
   keeps the original pixel dimensions, so the output scales back exactly.
2. Threshold at 128: darker pixels are ink.
3. Emit a directed unit edge for every side of an ink pixel that borders a
   non-ink pixel, oriented clockwise around the pixel. Shared sides cancel,
   so every vertex has as many edges in as out, and the edges split into
   closed loops.
4. Chain edges into loops, drop loops enclosing less than ``min_area``
   pixels (specks), and remove collinear vertices so straight runs become one
   segment.

It does not fit Bezier curves (potrace's later stages): edges stay axis
aligned at the traced resolution. That is the honest limit of this tracer.
"""

from __future__ import annotations

import io
from dataclasses import dataclass

import numpy as np
from PIL import Image

DEFAULT_MAX_SIDE = 1024
DEFAULT_MIN_AREA = 4
INK_THRESHOLD = 128


@dataclass(frozen=True)
class TraceResult:
    svg: bytes
    path_count: int
    traced_width: int
    traced_height: int
    source_width: int
    source_height: int


def _load_ink_mask(image_data: bytes, max_side: int) -> tuple[np.ndarray, int, int]:
    with Image.open(io.BytesIO(image_data)) as img:
        img.load()
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            # Transparent areas are paper, not ink.
            rgba = img.convert("RGBA")
            background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            gray = Image.alpha_composite(background, rgba).convert("L")
        else:
            gray = img.convert("L")
    src_w, src_h = gray.size
    scale = min(1.0, max_side / max(src_w, src_h))
    if scale < 1.0:
        gray = gray.resize((max(1, round(src_w * scale)), max(1, round(src_h * scale))), Image.Resampling.LANCZOS)
    mask = np.less(np.asarray(gray, dtype=np.uint8), INK_THRESHOLD)
    return mask, src_w, src_h


def _boundary_edges(mask: np.ndarray) -> dict[tuple[int, int], list[tuple[int, int]]]:
    """Map each vertex to the end points of the boundary edges leaving it."""
    padded = np.pad(mask, 1, constant_values=False)
    core = padded[1:-1, 1:-1]
    top = core & ~padded[:-2, 1:-1]
    bottom = core & ~padded[2:, 1:-1]
    left = core & ~padded[1:-1, :-2]
    right = core & ~padded[1:-1, 2:]

    out: dict[tuple[int, int], list[tuple[int, int]]] = {}

    def add(ys: np.ndarray, xs: np.ndarray, dx0: int, dy0: int, dx1: int, dy1: int) -> None:
        for y, x in zip(ys.tolist(), xs.tolist(), strict=True):
            out.setdefault((x + dx0, y + dy0), []).append((x + dx1, y + dy1))

    # Clockwise around each ink pixel (screen coordinates, y down).
    ys, xs = np.nonzero(top)
    add(ys, xs, 0, 0, 1, 0)
    ys, xs = np.nonzero(right)
    add(ys, xs, 1, 0, 1, 1)
    ys, xs = np.nonzero(bottom)
    add(ys, xs, 1, 1, 0, 1)
    ys, xs = np.nonzero(left)
    add(ys, xs, 0, 1, 0, 0)
    return out


def _chain_loops(edges: dict[tuple[int, int], list[tuple[int, int]]]) -> list[list[tuple[int, int]]]:
    loops: list[list[tuple[int, int]]] = []
    while edges:
        start = next(iter(edges))
        loop = [start]
        current = start
        while True:
            targets = edges.get(current)
            if not targets:
                break
            nxt = targets.pop()
            if not targets:
                del edges[current]
            if nxt == start:
                break
            loop.append(nxt)
            current = nxt
        if len(loop) >= 4:
            loops.append(loop)
    return loops


def _simplify(loop: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Drop vertices that lie on a straight line between their neighbours."""
    n = len(loop)
    kept: list[tuple[int, int]] = []
    for i in range(n):
        px, py = loop[i - 1]
        cx, cy = loop[i]
        nx, ny = loop[(i + 1) % n]
        if (cx - px) * (ny - cy) - (cy - py) * (nx - cx) != 0:
            kept.append((cx, cy))
    return kept


def _area(loop: list[tuple[int, int]]) -> float:
    total = 0
    for i in range(len(loop)):
        x0, y0 = loop[i - 1]
        x1, y1 = loop[i]
        total += x0 * y1 - x1 * y0
    return abs(total) / 2.0


def trace_to_svg(
    image_data: bytes,
    *,
    max_side: int = DEFAULT_MAX_SIDE,
    min_area: int = DEFAULT_MIN_AREA,
    title: str | None = None,
) -> TraceResult:
    """Trace *image_data* (any Pillow-readable raster) into an SVG document.

    Raises ``ValueError`` if the bytes are not an image or contain no ink.
    """
    if not image_data:
        raise ValueError("no image data to vectorize")
    try:
        mask, src_w, src_h = _load_ink_mask(image_data, max_side)
    except (OSError, SyntaxError) as exc:
        raise ValueError("image data is not a readable raster image") from exc

    traced_h, traced_w = mask.shape
    loops = [_simplify(loop) for loop in _chain_loops(_boundary_edges(mask))]
    loops = [loop for loop in loops if len(loop) >= 3 and _area(loop) >= min_area]
    if not loops:
        raise ValueError("the image contains no line art to trace")

    sx = src_w / traced_w
    sy = src_h / traced_h

    def fmt(v: float) -> str:
        return f"{v:.2f}".rstrip("0").rstrip(".")

    parts: list[str] = []
    for loop in loops:
        x0, y0 = loop[0]
        segs = [f"M{fmt(x0 * sx)} {fmt(y0 * sy)}"]
        segs.extend(f"L{fmt(x * sx)} {fmt(y * sy)}" for x, y in loop[1:])
        segs.append("Z")
        parts.append("".join(segs))

    title_xml = ""
    if title:
        safe = title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        title_xml = f"  <title>{safe}</title>\n"
    svg = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {src_w} {src_h}" '
        f'width="{src_w}" height="{src_h}">\n'
        f"{title_xml}"
        f'  <rect width="{src_w}" height="{src_h}" fill="#ffffff"/>\n'
        f'  <path fill="#000000" fill-rule="evenodd" d="{" ".join(parts)}"/>\n'
        "</svg>\n"
    )
    return TraceResult(
        svg=svg.encode("utf-8"),
        path_count=len(loops),
        traced_width=traced_w,
        traced_height=traced_h,
        source_width=src_w,
        source_height=src_h,
    )
