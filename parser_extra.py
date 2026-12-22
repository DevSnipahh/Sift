"""Second HTML pass for image metadata, gallery widgets and markup recovery.

This parser works exclusively on the bytes already fetched by the crawler.
It never executes JavaScript, expands remote JSON-LD contexts or follows URLs.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from bs4 import BeautifulSoup


_MEDIA = {"img", "amp-img", "picture", "source", "image", "amp-anim"}
_EMBED = {"iframe", "frame", "embed", "object", "audio", "video"}
_PLAYER_SOURCES = {"data-src", "data-original", "data-lazy", "data-lazy-src",
                   "data-lazyload", "data-original-src"}
_IMAGE_KEYS = set("""
    image images imageurl imageurls thumbnail thumbnailurl primaryimageofpage
    featuredimage poster logo photo photos coverimage backgroundimage gallery
    fullimage fullsizeimage previewimage heroimage ogimage
""".split())
_IMAGE_ATTRS = set("""
    data-original data-full data-lazy data-src data-lazy-src data-lazyload
    data-original-src data-echo data-retina data-src-retina data-retina-src
    data-flickity-lazyload data-flickity-lazyload-src data-splide-lazy
    data-orig-file data-large-file data-medium-file data-full-url data-large
    data-image-url data-original-url data-zoom data-zoom-image data-zoom-src
    data-big data-hi-res-src data-high-res-src data-thumb-url data-pswp-src
    data-fancybox-href data-lazy-background data-bg-src data-bg-image
    data-src-small data-src-medium data-src-large data-photo data-lightbox-src
""".split())
_SRCSETS = {
    "srcset", "imagesrcset", "data-srcset", "data-lazy-srcset", "data-bgset",
    "data-flickity-lazyload-srcset", "data-splide-lazy-srcset",
}
_LINK_ATTRS = {"data-href", "data-link", "data-permalink", "data-page-url",
               "data-next-url", "data-next-page", "data-url"}
_PAGE_TYPES = {"article", "newsarticle", "blogposting", "webpage", "collectionpage",
               "imagegallery", "listitem", "product"}


@dataclass
class _Extra:
    source: str
    base: str = ""
    images: dict[str, None] = field(default_factory=dict)
    links: dict[str, None] = field(default_factory=dict)
    directives: set[str] = field(default_factory=set)

    def add(self, raw, *, image=True):
        if not isinstance(raw, str):
            return
        raw = raw.strip()
        if not raw or len(raw) > 8192 or raw.startswith(("#", "{", "[")):
            return
        if raw.lower().startswith(("data:", "javascript:", "blob:", "mailto:", "tel:")):
            return
        (self.images if image else self.links)[raw] = None


def _structured(extra, text, photo_context=False):
    """Extract typed fields from inert JSON, never arbitrary quoted strings."""
    from crawler import _PHOTO

    try:
        payload = json.loads(text)
    except (ValueError, RecursionError):
        return

    def visit(value, picture, depth):
        if depth > 40:
            return
        if isinstance(value, list):
            for entry in value:
                visit(entry, picture, depth + 1)
        elif isinstance(value, dict):
            kind = value.get("@type", "")
            types = {str(item).rsplit("/", 1)[-1].lower()
                     for item in (kind if isinstance(kind, list) else [kind])
                     if isinstance(item, str)}
            picture = picture or "imageobject" in types
            for key, child in value.items():
                name = key.lower().replace("_", "").replace("-", "")
                if name in _IMAGE_KEYS:
                    visit(child, True, depth + 1)
                elif picture and name in ("url", "src", "contenturl", "full", "original", "file"):
                    extra.add(child)
                elif picture and name == "@id" and isinstance(child, str):
                    if child.partition("?")[0].lower().endswith(_PHOTO):
                        extra.add(child)
                elif types & _PAGE_TYPES and name in ("url", "item"):
                    extra.add(child, image=False)
                elif isinstance(child, (list, dict)):
                    visit(child, picture and name in ("variants", "sizes", "sources"), depth + 1)
        elif picture and isinstance(value, str) and any(c in value for c in "/.?"):
            extra.add(value)

    visit(payload, photo_context, 0)


def _inspect(extra, markup, *, nested=False):
    from crawler import _AGENT, _CSS_URL, _PHOTO

    soup = BeautifulSoup(markup, "lxml", multi_valued_attributes=None)
    for tag in soup.find_all(True):
        name, attrs = tag.name, tag.attrs
        if name == "script":
            mime = attrs.get("type", "").partition(";")[0].strip().lower()
            if mime in ("application/ld+json", "application/json") and tag.string:
                _structured(extra, tag.string)
            continue
        if name == "noscript" and not nested and not tag.find(True):
            raw = tag.string or ""
            if "<" in raw and ">" in raw:
                _inspect(extra, str(raw), nested=True)
            continue
        if not attrs:
            continue
        if name == "base" and not nested and not extra.base:
            extra.base = attrs.get("href", "")
        prop = attrs.get("itemprop", "").lower()
        if name == "meta":
            key = (attrs.get("name") or attrs.get("property", "")).lower()
            if key in ("robots", _AGENT.lower()):
                extra.directives.update(re.split(r"[,\s]+", attrs.get("content", "").lower()))
            if key in ("msapplication-tileimage", "og:image", "twitter:image", "thumbnail"):
                extra.add(attrs.get("content"))
        if "nofollow" in attrs.get("rel", "").lower().split():
            continue
        if prop in _IMAGE_KEYS:
            extra.add(attrs.get("content") or attrs.get("href") or attrs.get("src"))
        if name in _MEDIA:
            if name != "source" or tag.parent.name == "picture" or attrs.get("type", "").startswith("image/"):
                extra.add(attrs.get("src"))
        if name in ("a", "area"):
            extra.add(attrs.get("href"), image=False)
        if name == "link" and "icon" in attrs.get("rel", "").lower():
            extra.add(attrs.get("href"))

        for key, raw in attrs.items():
            if not raw:
                continue
            if key in _IMAGE_ATTRS:

                if "url(" in raw.lower():
                    for match in _CSS_URL.finditer(raw):
                        extra.add(match.group(1))
                    continue
                looks_like_image = raw.partition("?")[0].lower().endswith(_PHOTO)
                if key in _PLAYER_SOURCES and not looks_like_image and not attrs.get("type","").lower().startswith("image/"):
                    if name in _EMBED:
                        if name in ("iframe", "frame"):
                            extra.add(raw, image=False)
                        continue
                    if name == "source" and tag.parent.name in ("audio", "video"):
                        continue
                if key=="data-full-url" and name not in _MEDIA and not looks_like_image:



                    extra.add(raw,image=False)
                    continue
                if name in _MEDIA - {"source"} or looks_like_image or (
                        key not in ("data-src", "data-lazy", "data-original") and "/" in raw):
                    extra.add(raw)
            elif key in _SRCSETS:
                for group in raw.split("|"):
                    for part in re.split(r",\s+|(?<=\d[wWxX]),", group.strip()):
                        if not part.strip():
                            continue
                        url = part.split(maxsplit=1)[0].rstrip(",")
                        parts = url.split(",")

                        if len(parts) > 1 and all(p.partition("?")[0].lower().endswith(_PHOTO) for p in parts):
                            for item in parts:
                                extra.add(item)
                        else:
                            extra.add(url)
            elif key in ("data-images", "data-gallery", "data-slides", "data-photos", "data-items"):
                if raw.lstrip().startswith(("[", "{")):
                    _structured(extra, raw, photo_context=True)
            elif key in _LINK_ATTRS and name in ("a", "area", "article", "li", "figure", "div", "span"):
                if "/" in raw or "." in raw or raw.startswith("?"):
                    extra.add(raw, image=False)


def parse_extra(data, source=""):
    """Run independently of the primary parser, including in another thread."""
    extra = _Extra(source)
    if data:
        _inspect(extra, data.decode("utf-8", "replace") if isinstance(data, bytes) else data)
    return extra


def merge_extra(document, extra):
    """Merge novel URLs in stable order without double-counting occurrences."""
    from crawler import _PHOTO, _account_or_action, _article_link, _is_archive, _join

    document.directives.update(extra.directives)
    follow = not document.directives.intersection({"nofollow", "none"})
    images = "noimageindex" not in document.directives
    document.apply_directives()
    if not document.base_set and extra.base:
        document.base = _join(document.base, extra.base) or document.base
    site = urlsplit(extra.source or document.base).hostname
    if follow:
        for raw in extra.links:
            url = _join(document.base, raw)
            if not url or url in document.links:
                continue
            if urlsplit(url).path.lower().endswith(_PHOTO):
                extra.images[url] = None
            elif _article_link(url, site):
                document.links[url] = _is_archive(url)
    if images:
        for raw in extra.images:
            url = _join(document.base, raw)
            if url and url not in document.images and not _account_or_action(urlsplit(url)):
                document.image(url)


def enrich(document, source, data):
    merge_extra(document, parse_extra(data, source))
