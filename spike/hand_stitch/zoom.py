"""Zoomed renders (30 px/mm) of an .emb.svg next to the photo: .venv/bin/python zoom.py IMAGE SVG WIDTH_MM OUT x,y,size ..."""
import sys

import cv2

import eval_fidelity as E
import typed as TY

if __name__ == "__main__":
    image, svg, width, out = sys.argv[1], sys.argv[2], float(sys.argv[3]), sys.argv[4]
    img = cv2.imread(image)
    s = width / img.shape[1]
    w, h, runs = E.read_emb_svg(svg)
    d = E.design_from_svg(w, h, runs)
    for i, c in enumerate(sys.argv[5:]):
        cx, cy, size = map(float, c.split(","))
        TY.crop(d, img, s, cx, cy, size, f"{out}_z{i}.png")
