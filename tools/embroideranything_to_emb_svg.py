"""Convert an external EmbroiderAnything pattern.npz into ThreadDigit .emb.svg."""

import argparse
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np

SVG = 'http://www.w3.org/2000/svg'
EMB = 'http://thread-digit.app/embroidery/v1'
INK = 'http://inkstitch.org/namespace'

for prefix, namespace in (('', SVG), ('emb', EMB), ('inkstitch', INK)):
    ET.register_namespace(prefix, namespace)


def attr(namespace, name):
    return f'{{{namespace}}}{name}'


def number(value):
    return format(float(value), '.12g')


def convert(source, color_limit=8):
    """Return a document and counts, without running or importing the upstream model."""
    if color_limit < 1:
        raise ValueError('color limit must be positive')
    with np.load(source, allow_pickle=False) as data:
        scale = float(data['scale_mm'].item())
        colors = np.asarray(data['stroke_colors'], dtype=float)
        layers = data['stroke_layers']
        if not np.isfinite(scale) or scale <= 0:
            raise ValueError('scale_mm must be positive and finite')
        if layers.ndim != 1 or not np.issubdtype(layers.dtype, np.integer) or np.any(layers < 0):
            raise ValueError('stroke_layers must contain nonnegative integers')
        if not len(layers) or colors.shape != (len(layers), 3):
            raise ValueError('expected one RGB triplet and layer per stroke')
        if not np.isfinite(colors).all() or np.any((colors < 0) | (colors > 1)):
            raise ValueError('stroke_colors must be finite RGB values from 0 to 1')
        keys = [f'stroke_{i:04d}' for i in range(len(layers))]
        if {key for key in data.files if key.startswith('stroke_') and key[7:].isdigit()} != set(keys):
            raise ValueError('stroke arrays do not match the layer list')
        strokes = [np.asarray(data[key], dtype=float) for key in keys]

    if any(s.ndim != 2 or s.shape[1] != 2 or len(s) < 2 or not np.isfinite(s).all() for s in strokes):
        raise ValueError('each stroke must contain at least two finite XY points')
    hexes = ['#%02X%02X%02X' % tuple(rgb) for rgb in np.rint(colors * 255).astype(int)]
    # Keep layer order and preserve relative order within each layer.
    order = sorted(range(len(strokes)), key=lambda index: layers[index])
    palette = {rgb: f't{index + 1}' for index, rgb in enumerate(dict.fromkeys(hexes[i] for i in order))}
    if len(palette) > color_limit:
        raise ValueError(f'pattern contains {len(palette)} colors (limit {color_limit}); regenerate with a smaller palette')

    low = np.min([s.min(axis=0) for s in strokes], axis=0)
    high = np.max([s.max(axis=0) for s in strokes], axis=0)
    span = (high - low) * scale
    if not np.isfinite(span).all():
        raise ValueError('scaled stitch bounds are not finite')
    # Keep a valid SVG viewport even for a perfectly straight stroke.
    width, height = (number(max(0.1, value)) for value in span)
    root = ET.Element(attr(SVG, 'svg'), {
        'width': width + 'mm', 'height': height + 'mm', 'viewBox': f'0 0 {width} {height}',
        attr(EMB, 'version'): '2.0', attr(EMB, 'units'): 'mm',
    })
    metadata = ET.SubElement(root, attr(SVG, 'metadata'))
    design = ET.SubElement(metadata, attr(EMB, 'design'), {
        'elementCount': str(len(strokes)), 'widthMm': width, 'heightMm': height,
        'notes': 'External research pattern; inspect stitches and settings before machine use.',
    })
    threads = ET.SubElement(design, attr(EMB, 'palette'))
    for rgb, thread_id in palette.items():
        ET.SubElement(threads, attr(EMB, 'thread'), {
            'id': thread_id, 'catalog': 'External RGB', 'code': rgb[1:], 'name': rgb, 'rgb': rgb,
        })

    previous = None
    blocks = 0
    for index in order:
        rgb = hexes[index]
        if rgb != previous:
            blocks += 1
            previous = rgb
        points = ' '.join(
            f'{number((x - low[0]) * scale)},{number((high[1] - y) * scale)}' for x, y in strokes[index]
        )
        ET.SubElement(root, attr(SVG, 'polyline'), {
            'points': points, 'fill': 'none', 'stroke': rgb, 'stroke-width': '0.25',
            attr(INK, 'stroke_method'): 'manual_stitch', attr(INK, 'trim_after'): 'true',
            attr(EMB, 'elementType'): 'manual_stitch', attr(EMB, 'threadId'): palette[rgb],
        })

    return ET.ElementTree(root), {
        'colors': len(palette), 'sequences': len(strokes),
        'stitches': sum(len(stroke) - 1 for stroke in strokes), 'color blocks': blocks,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--color-limit', type=int, default=8)
    args = parser.parse_args()
    if args.source.resolve() == args.output.resolve():
        parser.error('source and output must be different files')
    try:
        document, stats = convert(args.source, args.color_limit)
        with args.output.open('xb') as output:
            ET.indent(document)
            document.write(output, encoding='utf-8', xml_declaration=True)
    except (OSError, KeyError, ValueError) as error:
        parser.exit(1, f'{error}\n')
    print(', '.join(f'{count} {label}' for label, count in stats.items()))


if __name__ == '__main__':
    main()
