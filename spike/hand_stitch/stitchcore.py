"""Shared data contract, renderer, metrics and .emb.svg writer for the hand-stitch spike.

Coordinates are millimetres, origin top-left, Y down (same as .emb.svg).
A design is a flat machine command list, in sewing order:
    Cmd(x, y, op, color, tag)
op:  STITCH (needle down at x,y), JUMP (move without stitching), TRIM, COLOR_CHANGE (switch to `color`)
tag: what produced the stitch: 'fill', 'fur', 'satin', 'bean', 'run', 'travel', 'underlay', ...
'travel' stitches are real stitches whose only job is to connect; they must end up covered by later stitches.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from xml.sax.saxutils import quoteattr

import cv2
import numpy as np

STITCH, JUMP, TRIM, COLOR_CHANGE = "STITCH", "JUMP", "TRIM", "COLOR_CHANGE"


@dataclass
class Cmd:
    x: float
    y: float
    op: str
    color: int
    tag: str = ""


@dataclass
class Thread:
    rgb: tuple[int, int, int]
    name: str = ""


@dataclass
class Design:
    width_mm: float
    height_mm: float
    threads: list[Thread]
    cmds: list[Cmd] = field(default_factory=list)
    notes: dict = field(default_factory=dict)

    # --- builder helpers -------------------------------------------------
    def _pos(self):
        for c in reversed(self.cmds):
            if c.op in (STITCH, JUMP):
                return c.x, c.y
        return None

    def _color(self):
        for c in reversed(self.cmds):
            if c.op == COLOR_CHANGE:
                return c.color
        return None

    def color(self, idx: int):
        if self._color() != idx:
            self.cmds.append(Cmd(0, 0, COLOR_CHANGE, idx))  # the first one just selects the starting thread
        return self

    def stitch(self, x, y, tag="", max_len=None):
        """Needle point; splits segments longer than max_len into equal stitches."""
        col = self._color()
        assert col is not None, "call design.color() first"
        p = self._pos()
        if max_len and p is not None:
            d = math.hypot(x - p[0], y - p[1])
            n = int(math.ceil(d / max_len))
            for i in range(1, n):
                t = i / n
                self.cmds.append(Cmd(p[0] + (x - p[0]) * t, p[1] + (y - p[1]) * t, STITCH, col, tag))
        self.cmds.append(Cmd(x, y, STITCH, col, tag))
        return self

    def jump(self, x, y, trim=False):
        col = self._color()
        if trim:
            self.cmds.append(Cmd(0, 0, TRIM, col))
        self.cmds.append(Cmd(x, y, JUMP, col))
        return self


# --- metrics -----------------------------------------------------------------

def segments(design: Design):
    """Yield (x0, y0, x1, y1, color, tag, index) for every real thread segment, in sewing order."""
    prev = None  # previous needle point that is connected by thread
    for i, c in enumerate(design.cmds):
        if c.op == STITCH:
            if prev is not None:
                yield prev[0], prev[1], c.x, c.y, c.color, c.tag, i
            prev = (c.x, c.y)
        elif c.op in (JUMP,):
            # a jump leaves a thread on the surface unless trimmed; we count it, but draw nothing
            prev = (c.x, c.y)
        elif c.op in (TRIM, COLOR_CHANGE):
            prev = None


def _line_box(x0, y0, x1, y1, ppm, th, h, w):
    """Pixel line drawn into a small crop (same pixels as cv2.line on the full raster): (crop, (ox, oy)).
    Speed helper: drawing into a full-size zeroed raster per segment made metrics O(segments x pixels)."""
    p0, p1 = (int(x0 * ppm), int(y0 * ppm)), (int(x1 * ppm), int(y1 * ppm))
    r = th + 2
    ox, oy = max(0, min(p0[0], p1[0]) - r), max(0, min(p0[1], p1[1]) - r)
    ex, ey = min(w, max(p0[0], p1[0]) + r + 1), min(h, max(p0[1], p1[1]) + r + 1)
    if ex <= ox or ey <= oy:
        return np.zeros((0, 0), np.uint8), (ox, oy)
    m = np.zeros((ey - oy, ex - ox), np.uint8)
    cv2.line(m, (p0[0] - ox, p0[1] - oy), (p1[0] - ox, p1[1] - oy), 1, th)
    return m, (ox, oy)


def metrics(design: Design, ppm: float = 10.0, min_len=0.5, max_len=12.1, auto_trim_jump_mm=3.0) -> dict:
    # user limits: hard 0.5..14 mm (DST caps a stitch at 12.1 mm); optimal 1..5 mm
    cmds = design.cmds
    stitches = [c for c in cmds if c.op == STITCH]
    trims = sum(1 for c in cmds if c.op == TRIM)
    color_changes = max(0, sum(1 for c in cmds if c.op == COLOR_CHANGE) - 1)
    jumps = [c for c in cmds if c.op == JUMP]
    # jumps longer than auto_trim_jump_mm are trimmed by most machines/converters anyway
    long_jumps = 0
    last = None
    for c in cmds:
        if c.op == JUMP and last is not None and math.hypot(c.x - last[0], c.y - last[1]) > auto_trim_jump_mm:
            long_jumps += 1
        if c.op in (STITCH, JUMP):
            last = (c.x, c.y)
    segs = list(segments(design))
    lens = np.array([math.hypot(s[2] - s[0], s[3] - s[1]) for s in segs]) if segs else np.zeros(0)
    too_short = int(np.sum((lens > 1e-6) & (lens < min_len)))
    too_long = int(np.sum(lens > max_len))

    # uncovered travel: rasterise each travel segment, check whether later segments cover it
    h, w = int(design.height_mm * ppm) + 1, int(design.width_mm * ppm) + 1
    thread_px = max(1, int(round(0.4 * ppm)))
    later_cover = np.zeros((h, w), np.uint8)
    travel_len = 0.0
    uncovered_len = 0.0
    for s in reversed(segs):
        x0, y0, x1, y1, col, tag, _ = s
        L = math.hypot(x1 - x0, y1 - y0)
        if tag == "travel" and L > 0:
            travel_len += L
            m, (ox, oy) = _line_box(x0, y0, x1, y1, ppm, 1, h, w)
            tot = m.sum()
            if tot:
                sub = later_cover[oy:oy + m.shape[0], ox:ox + m.shape[1]]
                uncovered_len += L * float((m & (1 - sub)).sum()) / float(tot)
        cv2.line(later_cover, (int(x0 * ppm), int(y0 * ppm)), (int(x1 * ppm), int(y1 * ppm)), 1, thread_px)

    # stacking: thread-pixels per pixel (how many threads cross a point)
    stack = np.zeros((h, w), np.uint16)
    for x0, y0, x1, y1, *_ in segs:
        m, (ox, oy) = _line_box(x0, y0, x1, y1, ppm, thread_px, h, w)
        stack[oy:oy + m.shape[0], ox:ox + m.shape[1]] += m
    covered = stack > 0
    per_color = {}
    for s in segs:
        per_color.setdefault(s[4], 0)
        per_color[s[4]] += 1
    runs = _runs_per_color(design)
    return {
        "size_mm": f"{design.width_mm:.0f}x{design.height_mm:.0f}",
        "colors": len({c.color for c in stitches}),
        "stitches": len(stitches),
        "trims": trims,
        "color_changes": color_changes,
        "jumps": len(jumps),
        "jumps_over_auto_trim": long_jumps,
        "runs_per_color": runs,
        "stitch_len_min_mm": round(float(lens[lens > 1e-6].min()), 2) if len(lens) else 0,
        "stitch_len_max_mm": round(float(lens.max()), 2) if len(lens) else 0,
        "stitch_len_median_mm": round(float(np.median(lens)), 2) if len(lens) else 0,
        "too_short": too_short,
        "under_1mm": int(np.sum((lens > 1e-6) & (lens < 1.0))),
        "share_1_5mm": round(float(np.mean((lens >= 1.0) & (lens <= 5.0))), 3) if len(lens) else 0,
        "too_long": too_long,
        "travel_mm": round(travel_len, 1),
        "uncovered_travel_mm": round(uncovered_len, 1),
        "stack_p99": int(np.percentile(stack[covered], 99)) if covered.any() else 0,
        "stack_max": int(stack.max()),
    }


def _runs_per_color(design: Design) -> dict:
    """Number of separately started runs per color (1 = sewn without a single trim/jump)."""
    runs: dict[int, int] = {}
    starting = True
    for c in design.cmds:
        if c.op in (TRIM, JUMP, COLOR_CHANGE):
            starting = True
        elif c.op == STITCH and starting:
            runs[c.color] = runs.get(c.color, 0) + 1
            starting = False
    return runs


# --- rendering ---------------------------------------------------------------

def _fabric(h, w, rgb=(236, 232, 224), seed=0):
    rng = np.random.default_rng(seed)
    base = np.empty((h, w, 3), np.float32)
    base[:] = rgb[::-1]
    weave = (np.sin(np.arange(w) * 1.3)[None, :] + np.sin(np.arange(h) * 1.3)[:, None]) * 3
    base += weave[..., None] + rng.normal(0, 2.5, (h, w, 1))
    return np.clip(base, 0, 255).astype(np.uint8)


def render(design: Design, path: str, ppm: float = 10.0, debug: bool = False, ss: int = 2,
           fabric_rgb=(236, 232, 224)):
    """Draw stitches in sewing order as thread-width segments with sheen. No photo underneath.

    debug=True draws travel stitches magenta, jumps as dashed red lines and trims as red crosses.
    """
    S = ppm * ss
    h, w = int(design.height_mm * S) + 1, int(design.width_mm * S) + 1
    img = _fabric(h, w, fabric_rgb)
    tw = max(1, int(round(0.4 * S)))  # 40wt thread ~0.4 mm wide when laid flat
    for x0, y0, x1, y1, col, tag, _ in segments(design):
        r, g, b = design.threads[col].rgb
        p0, p1 = (int(x0 * S), int(y0 * S)), (int(x1 * S), int(y1 * S))
        if debug and tag == "travel":
            cv2.line(img, p0, p1, (255, 0, 255), tw, cv2.LINE_AA)
            continue
        dark = (int(b * 0.62), int(g * 0.62), int(r * 0.62))
        lite = tuple(int(min(255, v * 1.18 + 22)) for v in (b, g, r))
        cv2.line(img, p0, p1, dark, tw + max(1, tw // 3), cv2.LINE_AA)  # shadow edge
        cv2.line(img, p0, p1, (b, g, r), tw, cv2.LINE_AA)
        if tw >= 3:
            cv2.line(img, p0, p1, lite, max(1, tw // 3), cv2.LINE_AA)  # sheen
        cv2.circle(img, p1, max(1, tw // 3), dark, -1, cv2.LINE_AA)  # needle hole
    if debug:
        last = None
        for c in design.cmds:
            if c.op == JUMP and last is not None:
                cv2.line(img, (int(last[0] * S), int(last[1] * S)), (int(c.x * S), int(c.y * S)), (0, 0, 255), 1,
                         cv2.LINE_AA)
            if c.op == TRIM and last is not None:
                x, y = int(last[0] * S), int(last[1] * S)
                cv2.drawMarker(img, (x, y), (0, 0, 255), cv2.MARKER_TILTED_CROSS, 6 * ss, 2)
            if c.op in (STITCH, JUMP):
                last = (c.x, c.y)
    if ss > 1:
        img = cv2.resize(img, (img.shape[1] // ss, img.shape[0] // ss), interpolation=cv2.INTER_AREA)
    cv2.imwrite(path, img)
    return path


# --- .emb.svg ------------------------------------------------------------------

def write_emb_svg(design: Design, path: str, name: str = "spike"):
    """One manual_stitch polyline per uninterrupted run; trim_after where the machine trims."""
    W, H = design.width_mm, design.height_mm
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:inkstitch="http://inkstitch.org/namespace" '
        f'xmlns:emb="http://thread-digit.app/embroidery/v1" width="{W:.2f}mm" height="{H:.2f}mm" '
        f'viewBox="0 0 {W:.2f} {H:.2f}" emb:version="2.0" emb:units="mm">',
        "  <metadata>",
    ]
    runs = []  # (color, points, trim_after)
    cur, col = [], None
    for c in design.cmds:
        if c.op == STITCH:
            if not cur or (c.x, c.y) != cur[-1]:  # the run already starts at the jump target
                cur.append((c.x, c.y))
            col = c.color
        elif c.op in (JUMP, TRIM, COLOR_CHANGE):
            if len(cur) >= 2:
                runs.append([col, cur, c.op == TRIM])
            elif runs and c.op == TRIM:
                runs[-1][2] = True
            cur = [(c.x, c.y)] if c.op == JUMP else []
    if len(cur) >= 2:
        runs.append([col, cur, False])
    out.append(f'    <emb:design name={quoteattr(name)} author="thread_digit spike" elementCount="{len(runs)}" '
               f'widthMm="{W:.2f}" heightMm="{H:.2f}">')
    out.append("      <emb:palette>")
    for i, t in enumerate(design.threads):
        hexc = "#%02X%02X%02X" % t.rgb
        out.append(f'        <emb:thread id="c{i}" catalog="spike" code="c{i}" name={quoteattr(t.name or hexc)} '
                   f'rgb="{hexc}" percentage="100.0"/>')
    out += ["      </emb:palette>", "    </emb:design>", "  </metadata>"]
    for col, pts, trim in runs:
        hexc = "#%02X%02X%02X" % design.threads[col].rgb
        p = " ".join(f"{x:.2f},{y:.2f}" for x, y in pts)
        trim_attr = ' inkstitch:trim_after="true"' if trim else ""
        out.append(f'  <polyline emb:elementType="manual_stitch" emb:threadId="c{col}"{trim_attr} '
                   f'inkstitch:stroke_method="manual_stitch" points="{p}" fill="none" stroke="{hexc}" '
                   f'stroke-width="0.3" stroke-linecap="round" stroke-linejoin="round"/>')
    out.append("</svg>")
    with open(path, "w") as f:
        f.write("\n".join(out))
    return len(runs)


if __name__ == "__main__":
    # self-check: two colors, a covered travel, one trim
    d = Design(20, 10, [Thread((200, 40, 40)), Thread((40, 40, 200))])
    d.color(0).stitch(1, 1).stitch(5, 1, tag="travel").stitch(5, 9, max_len=3).jump(10, 5, trim=True).stitch(12, 5)
    d.color(1)
    for y in np.arange(0.5, 2, 0.4):
        d.stitch(0.5, y, max_len=4).stitch(6, y, max_len=4)
    m = metrics(d)
    assert m["trims"] == 1 and m["color_changes"] == 1 and m["colors"] == 2, m
    assert m["too_long"] == 0, m
    assert m["travel_mm"] == 4.0 and m["uncovered_travel_mm"] < 1.0, m
    assert m["runs_per_color"] == {0: 2, 1: 1}, m
    print("stitchcore self-check ok", m)
