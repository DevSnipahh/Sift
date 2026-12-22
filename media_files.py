"""Decode image content locally. Never give source markup to a web preview."""
from __future__ import annotations

import io
import math
import re
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

try:
    import pillow_heif
    pillow_heif.register_heif_opener(thumbnails=False, decode_threads=2)
except ImportError:
    pass

try:
    import pillow_jxl
except ImportError:
    pass


MAX_PIXELS = 32_000_000
FORMATS = {
    "JPEG": "jpg", "PNG": "png", "GIF": "gif", "WEBP": "webp", "AVIF": "avif",
    "BMP": "bmp", "TIFF": "tif", "ICO": "ico", "HEIF": "heic", "JXL": "jxl",
    "JPEG2000": "jp2", "ICNS": "icns", "CUR": "cur", "MPO": "mpo",
    "DIB": "dib", "PCX": "pcx", "TGA": "tga", "QOI": "qoi", "PPM": "pnm",
    "PSD": "psd", "DDS": "dds", "XBM": "xbm", "XPM": "xpm", "SGI": "sgi",
}


Image.init()
_READERS = [fmt for fmt in FORMATS if fmt in Image.OPEN]
_SVG_NS = "http://www.w3.org/2000/svg"
_SVG_LIMIT = 1024 * 1024
_SVG_TAGS = {
    "svg", "g", "path", "rect", "circle", "ellipse", "line", "polyline",
    "polygon", "defs", "linearGradient", "radialGradient", "stop", "clipPath",
    "title", "desc",
}
_PAINT = set("""
    color display visibility fill fill-rule fill-opacity opacity
    stroke stroke-width stroke-linecap stroke-linejoin stroke-miterlimit
    stroke-dasharray stroke-dashoffset stroke-opacity clip-path clip-rule
    stop-color stop-opacity color-interpolation shape-rendering vector-effect
""".split())
_SVG_ATTRS = _PAINT | set("""
    id class role focusable version baseProfile viewBox preserveAspectRatio
    width height x y x1 y1 x2 y2 cx cy r rx ry fx fy fr d points
    transform gradientTransform gradientUnits spreadMethod clipPathUnits
    style offset pathLength
""".split())
_LOCAL_PAINT = re.compile(r"url\(\s*#[\w.-]+\s*\)", re.I)


def _check_size(image: Image.Image) -> None:
    if image.width * image.height > MAX_PIXELS:
        raise ValueError("This image is larger than 32 megapixels.")


def validate_reference(image: Image.Image) -> None:
    _check_size(image)
    if min(image.size) < 24:
        raise ValueError("Choose a region at least 24 pixels wide and tall.")


def _svg_size(root: ET.Element) -> tuple[int, int]:

    view = root.get("viewBox", "")
    vw = vh = 512.0
    if view:
        left, top, vw, vh = map(float, re.split(r"[\s,]+", view.strip()))
        if not (math.isfinite(left) and math.isfinite(top)):
            raise ValueError("Invalid SVG viewBox.")

    def length(key, fallback):
        raw = root.get(key, "").strip()
        if not raw or raw.endswith("%"):
            return fallback
        return float(raw.removesuffix("px"))

    width = length("width", vw)
    height = length("height", vh)
    if not all(math.isfinite(n) and 0 < n <= 1e7 for n in (vw, vh, width, height)):
        raise ValueError("Invalid SVG dimensions.")
    if width * height > MAX_PIXELS:
        raise ValueError("This image is larger than 32 megapixels.")
    if not view:

        root.set("viewBox", f"0 0 {width} {height}")
    scale = min(1.0, 2048 / max(width, height))
    return max(1, round(width * scale)), max(1, round(height * scale))


def _svg_png(data: bytes) -> bytes:
    """Only rasterize a bounded, static subset of SVG, with no resources."""
    if len(data) > _SVG_LIMIT:
        raise ValueError("SVG exceeds the 1 MiB artwork limit.")
    text = data.decode("utf-8-sig").strip()
    text = re.sub(r"^<\?xml\s+[^?]*\?>", "", text, count=1)
    if "<?" in text or re.search(r"<!\s*(?:DOCTYPE|ENTITY)", text, re.I):
        raise ValueError("SVG declarations and external resources are unsupported.")
    root = ET.fromstring(text)
    if root.tag not in ("svg", f"{{{_SVG_NS}}}svg"):
        raise ValueError("Expected an image, received a different document.")



    pending = [(root, 1)]
    count = 0
    while pending:
        element, depth = pending.pop()
        count += 1
        if depth > 40 or count > 6000:
            raise ValueError("SVG is too complex to preview.")
        element.tag = element.tag.removeprefix(f"{{{_SVG_NS}}}")
        if element.tag not in _SVG_TAGS:
            raise ValueError("SVG contains unsupported elements.")
        for key, value in element.attrib.items():
            if key not in _SVG_ATTRS and not key.startswith(("aria-", "data-")):
                raise ValueError("SVG contains unsupported attributes.")

            plain = _LOCAL_PAINT.sub("", value).lower()
            if any(token in plain for token in ("url", "@", "\\", "/*", "://", "data:", "file:")):
                raise ValueError("SVG requires a resource that is not allowed.")
            if key == "style":
                for part in value.split(";"):
                    if part.strip() and part.partition(":")[0].strip().lower() not in _PAINT:
                        raise ValueError("SVG contains unsupported styles.")
        pending.extend((child, depth + 1) for child in element)

    width, height = _svg_size(root)
    root.set("xmlns", _SVG_NS)
    root.set("width", str(width))
    root.set("height", str(height))
    try:
        import resvg_py
    except ImportError as exc:
        raise ValueError("Install resvg-py to read standalone SVG files.") from exc
    return resvg_py.svg_to_bytes(
        svg_string=ET.tostring(root, encoding="unicode"), skip_system_fonts=True,
        width=width, height=height,
    )


def _rgb(image: Image.Image) -> Image.Image:
    if image.has_transparency_data:
        rgba = image if image.mode == "RGBA" else image.convert("RGBA")
        background = Image.new("RGB", rgba.size, "white")
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    if image.mode.startswith("I;16"):
        image = image.convert("I").point(lambda x: x * (1 / 257))
    return image.convert("RGB")


def _read(stream) -> tuple[Image.Image, str]:
    stream.seek(0)
    prefix = stream.read(1024).removeprefix(b"\xef\xbb\xbf").lstrip()
    stream.seek(0)
    ext = None
    if prefix.startswith((b"<", b"\x1f\x8b")):
        data = stream.read(_SVG_LIMIT + 1)
        if data.startswith(b"\x1f\x8b"):
            inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
            data = inflater.decompress(data, _SVG_LIMIT + 1)
            if not inflater.eof or inflater.unused_data:
                raise ValueError("Invalid or oversized compressed SVG.")
            ext = "svgz"
        else:
            ext = "svg"
        stream = io.BytesIO(_svg_png(data))
    with Image.open(stream, formats=_READERS) as opened:
        ext = ext or FORMATS[opened.format]
        _check_size(opened)

        ImageOps.exif_transpose(opened, in_place=True)
        _check_size(opened)
        return _rgb(opened), ext


def decode(source: Path | io.BytesIO) -> tuple[Image.Image, str]:
    """Read by file signature, normalize orientation and flatten onto white."""
    try:
        if isinstance(source, (str, Path)):
            with Path(source).open("rb") as stream:
                return _read(stream)
        return _read(source)
    except (UnidentifiedImageError, ET.ParseError, UnicodeDecodeError, zlib.error) as exc:
        raise ValueError("This file is not a supported image or is damaged.") from exc
    except Image.DecompressionBombError as exc:
        raise ValueError("This image is larger than 32 megapixels.") from exc


preview_quality=86

def thumbnail(image: Image.Image) -> bytes:
    """Generate an independent JPEG preview without changing the source."""
    scale = min(1.0, 420 / image.width, 300 / image.height)
    if scale < 1:
        size = tuple(max(1, round(d * scale)) for d in image.size)
        image = image.resize(size, Image.Resampling.LANCZOS, reducing_gap=2.0)
    with io.BytesIO() as data:
        _rgb(image).save(data, format="JPEG", quality=preview_quality)
        return data.getvalue()
