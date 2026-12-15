"""Export the shared vector mark and selected wordmark into application contexts."""

import argparse
import re
import struct
import zlib
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[2]
BRAND = ROOT / "assets/brand"


TILE_SAMPLES = 8


def mark_coverage(geometry: str, size: int) -> list[list[float]]:
    """Return the share of each pixel of a size × size tile the mark covers."""
    edges = []
    x = y = start = 0.0
    for command, value in re.findall(r"([MHVZ])([^MHVZ]*)", geometry):
        numbers = [float(n) for n in value.split()]
        if command == "M":
            x, y = numbers
            start = y
        elif command == "H":
            x = numbers[0]
        elif command == "V":
            edges.append((x, *sorted((y, numbers[0]))))
            y = numbers[0]
        else:
            if y != start:
                edges.append((x, *sorted((y, start))))
            y = start
    if not edges:
        raise ValueError("The mark must be drawn with absolute M, H, V and Z commands")
    scale = size / 64
    coverage = [[0.0] * size for _ in range(size)]
    for row in range(size * TILE_SAMPLES):
        sample = (row + 0.5) / TILE_SAMPLES / scale
        crossings = sorted(ex for ex, top, bottom in edges if top <= sample < bottom)
        pixels = coverage[row // TILE_SAMPLES]
        for left, right in zip(crossings[::2], crossings[1::2]):
            left, right = left * scale, right * scale
            for column in range(int(left), min(size, int(right) + 1)):
                share = min(right, column + 1) - max(left, column)
                if share > 0:
                    pixels[column] += share / TILE_SAMPLES
    return coverage


def tile_png(geometry: str, size: int, rgba: bool = False) -> bytes:
    """Draw the white mark on a solid black square as a PNG.

    The image data is written in stored deflate blocks so the bytes do not
    depend on the zlib build that runs the export check.
    """
    rows = b""
    for pixels in mark_coverage(geometry, size):
        values = [round(255 * min(1.0, share)) for share in pixels]
        if rgba:
            values = [channel for value in values for channel in (value,) * 3 + (255,)]
        rows += b"\0" + bytes(values)
    stored = b""
    for start in range(0, len(rows), 65535):
        block = rows[start : start + 65535]
        final = start + 65535 >= len(rows)
        stored += struct.pack("<BHH", final, len(block), len(block) ^ 0xFFFF) + block
    data = b"\x78\x01" + stored + struct.pack(">I", zlib.adler32(rows))

    def chunk(kind: bytes, body: bytes) -> bytes:
        checksum = struct.pack(">I", zlib.crc32(kind + body))
        return struct.pack(">I", len(body)) + kind + body + checksum

    header = struct.pack(">IIBBBBB", size, size, 8, 6 if rgba else 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", data)
        + chunk(b"IEND", b"")
    )


def tile_ico(geometry: str, size: int) -> bytes:
    """Wrap one RGBA tile PNG in an ICO container for /favicon.ico requests."""
    image = tile_png(geometry, size, rgba=True)
    return (
        struct.pack("<HHH", 0, 1, 1)
        + struct.pack("<BBBBHHII", size, size, 0, 0, 1, 32, len(image), 22)
        + image
    )


def exports() -> dict[Path, str | bytes]:
    source = (BRAND / "logo.svg").read_text(encoding="utf-8")
    wordmark = (BRAND / "wordmark.svg").read_text(encoding="utf-8")
    path = ElementTree.fromstring(source).find("{http://www.w3.org/2000/svg}path")
    if path is None:
        raise ValueError("The vector master must contain its mark path")
    geometry = path.attrib["d"]
    adaptive = source.replace(
        "  <path ",
        "  <style>:root{color:#000}@media(prefers-color-scheme:dark)"
        "{:root{color:#fff}}</style>\n  <path ",
    )
    black = source.replace('fill="currentColor"', 'fill="#000"')
    white = source.replace('fill="currentColor"', 'fill="#fff"')
    favicon = adaptive.replace(
        'viewBox="0 0 64 64" width="64" height="64"',
        'viewBox="8 8 48 48" width="48" height="48"',
    )
    touch = tile_png(geometry, 180)
    ico = tile_ico(geometry, 32)
    icon = source.replace(' id="mark"', "").replace(
        ' role="img"', ' aria-hidden="true" focusable="false"'
    )
    output = {
        BRAND / "logo-black.svg": black,
        BRAND / "logo-white.svg": white,
        BRAND / "favicon.svg": favicon,
        BRAND / "favicon.ico": ico,
        BRAND / "apple-touch-icon.png": touch,
        ROOT / "frontend/public/brand/logo.svg": source,
        ROOT / "frontend/public/brand/wordmark.svg": wordmark,
        ROOT / "frontend/public/favicon.svg": favicon,
        ROOT / "frontend/public/favicon.ico": ico,
        ROOT / "frontend/public/apple-touch-icon.png": touch,
        ROOT / "docs/assets/brand/logo.svg": adaptive,
        ROOT / "docs/assets/brand/logo-black.svg": black,
        ROOT / "docs/assets/brand/logo-white.svg": white,
        ROOT / "docs/assets/brand/favicon.svg": favicon,
        ROOT / "docs/assets/brand/apple-touch-icon.png": touch,
        ROOT / "backend/libs/core/src/off_key_core/favicon.svg": favicon,
        ROOT / "docs/overrides/.icons/brand/aberration.svg": icon,
    }
    landing = ROOT / "sites/landing/landing.html.j2"
    template = landing.read_text(encoding="utf-8")
    template, marks = re.subn(
        r'(<svg class="brand-mark"[^>]*>).*?(</svg>)',
        rf'\g<1><path fill="currentColor" d="{geometry}"/>\g<2>',
        template,
        count=1,
        flags=re.DOTALL,
    )
    if marks != 1:
        raise ValueError("Expected one public-page brand-mark SVG")
    output[landing] = template
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Fail on stale exports")
    args = parser.parse_args()
    stale = []
    for destination, expected in exports().items():
        data = expected.encode("utf-8") if isinstance(expected, str) else expected
        if destination.exists() and destination.read_bytes() == data:
            continue
        stale.append(destination.relative_to(ROOT).as_posix())
        if not args.check:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
    if args.check and stale:
        print("Regenerate brand assets with: python assets/brand/export.py")
        print("\n".join(stale))
        return 1
    print("Brand assets match the master." if args.check else "Brand assets exported.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
