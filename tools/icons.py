from pathlib import Path
import struct
import resvg_py

root = Path(__file__).resolve().parents[1]
svg = (root / "static/logo.svg").read_text(encoding="utf-8")
sizes = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
header = bytearray(struct.pack("<HHH", 0, 1, len(sizes)))
payload = bytearray()
for size in sizes:
    png = resvg_py.svg_to_bytes(svg_string=svg, width=size, height=size)
    offset = 6 + 16 * len(sizes) + len(payload)
    header.extend(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(png), offset))
    payload.extend(png)
    if size in (16, 32, 48, 128):
        (root / f"extension/icon{size}.png").write_bytes(png)
(root / "static/Sift.ico").write_bytes(header + payload)
