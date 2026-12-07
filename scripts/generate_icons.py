#!/usr/bin/env python3
"""Generate the 64x64 SVG icon from assets/logo.png and copy both into the component's Resources folder."""
import argparse
import base64
import json
from pathlib import Path
import struct
import sys
import zlib

ROOT = Path(__file__).resolve().parents[1]
# PNG-in-SVG: one 64x64 <image> whose data URI is the byte-identical logo.png.
SVG_HEADER = (
    '<?xml version="1.0" encoding="UTF-8" standalone="no" ?>\n'
    '<svg xmlns="http://www.w3.org/2000/svg" height="64" viewport-fill-opacity="0" '
    'width="64" xmlns:xlink="http://www.w3.org/1999/xlink">\n\n'
    '  <image height="64" width="64" x="0" xlink:href="data:image/png;base64,')
SVG_FOOTER = '" y="0"/>\n\n</svg>\n'


def validate_png(png):
    """Require a well-formed 1024x1024 8-bit RGBA PNG; ancillary chunks are allowed."""
    if png[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("logo.png is not a PNG")
    position = 8
    kinds = []
    while position < len(png):
        if position + 12 > len(png):
            raise ValueError("logo.png is truncated")
        length = struct.unpack(">I", png[position:position + 4])[0]
        kind = png[position + 4:position + 8]
        payload = png[position + 8:position + 8 + length]
        if len(payload) != length or position + 12 + length > len(png):
            raise ValueError("logo.png is truncated")
        checksum = struct.unpack(">I", png[position + 8 + length:position + 12 + length])[0]
        if checksum != zlib.crc32(kind + payload) & 0xffffffff:
            raise ValueError("logo.png has a corrupt " + kind.decode("latin-1") + " chunk")
        if not kinds and kind == b"IHDR" and struct.unpack(">IIBBBBB", payload) != (1024, 1024, 8, 6, 0, 0, 0):
            raise ValueError("logo.png must be 1024x1024 8-bit RGBA")
        kinds.append(kind)
        position += length + 12
    if not kinds or kinds[0] != b"IHDR" or kinds[-1] != b"IEND" or b"IDAT" not in kinds:
        raise ValueError("logo.png must start with IHDR, contain IDAT and end with IEND")


def render_svg(png):
    """Build the canonical 64x64 SVG whose single data URI is the byte-identical PNG."""
    return (SVG_HEADER + base64.b64encode(png).decode("ascii") + SVG_FOOTER).encode("utf-8")


def generate(root, check=False):
    """Derive assets/logo.svg and copy logo.png/logo.svg into the component's Resources folder."""
    root = Path(root)
    config = json.loads((root / "template.json").read_text())
    source = root / "assets"
    directory = root / "component" / config["repository"] / "Resources"
    png = (source / "logo.png").read_bytes()
    validate_png(png)
    svg = render_svg(png)
    for path, content in ((source / "logo.svg", svg), (directory / "logo.png", png), (directory / "logo.svg", svg)):
        if path.is_symlink():
            raise ValueError("icon destination must not be a symlink: " + str(path))
        if check:
            if not path.is_file() or path.read_bytes() != content:
                raise ValueError("generated icon is missing or stale: " + str(path))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
    return directory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--check", action="store_true",
                        help="verify the generated SVG/Resources match assets/logo.png without writing")
    args = parser.parse_args()
    try:
        generate(args.root, args.check)
    except (ValueError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
