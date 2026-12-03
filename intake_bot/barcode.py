"""Barcodes: decode them from the item photos, or take what staff type.

The barcode is recorded per receipt line (bot column `barcode`, after the
import columns). Priority: typed by staff (caption / correction) > decoded
from the photo > digits Claude read under the bars, the last only when the
GTIN check digit is right (a misread digit almost always breaks it).
Nothing found -> blank; never guessed.
"""

from __future__ import annotations

import io
import logging
import re

log = logging.getLogger(__name__)

# "barcode 4901234567894", "bc: 4901234567894", "ean 4901-2345-67894"
TYPED = re.compile(r"(?<!\w)(?:barcode|barkode|bar\s*code|bc|ean|upc)\s*[:=]?\s*([0-9A-Za-z][0-9A-Za-z\- ]{2,40}[0-9A-Za-z])",
                   re.IGNORECASE)


def gtin_ok(code: str) -> bool:
    """EAN-8 / UPC-A / EAN-13 / GTIN-14 with a valid check digit."""
    if not code.isdigit() or len(code) not in (8, 12, 13, 14):
        return False
    body, check = code[:-1], int(code[-1])
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10 == check


def clean(value: str | None) -> str | None:
    """Normalise a typed or read value: spaces and dashes go; an all-digit
    value must be a valid GTIN or 4-20 digits (in-house codes); other codes
    (Code 128 etc.) 4-40 letters/digits. Anything else -> None."""
    if not value:
        return None
    v = re.sub(r"[\s\-]", "", value).upper()
    if v.isdigit():
        return v if gtin_ok(v) or 4 <= len(v) <= 20 else None
    return v if re.fullmatch(r"[0-9A-Z]{4,40}", v) else None


def from_text(text: str | None) -> tuple[str | None, str]:
    """(barcode, text without it) for a caption or correction."""
    if not text:
        return None, text or ""
    m = TYPED.search(text)
    if not m:
        return None, text
    # Take the leading run of the code only: "bc 4901234567894 ss silver" stops at the space
    # unless the next chunk is digits (codes typed in groups: "4 901234 567894").
    raw = m.group(1)
    parts, kept = raw.split(" "), []
    for p in parts:
        if kept and not p.replace("-", "").isdigit():
            break
        kept.append(p)
    code = clean(" ".join(kept))
    if not code:
        return None, text
    consumed = m.group(0)[: m.group(0).index(raw)] + " ".join(kept)
    return code, text.replace(consumed, " ", 1)


# "(rec barcode)", "rec bc", "rekam barcode", "record barcode": the photos are
# meant to carry the barcode(s): scan them and store what's found.
REC = re.compile(r"\(?\s*(?<![\w])(?:rec|rekam|record|scan)\s+(?:barcode|barkode|bar\s*code|bc)(?![\w])\s*\)?",
                 re.IGNORECASE)


def take_rec(text: str | None) -> tuple[bool, str | None]:
    """(flag present, text without it). Taken out first so the words after it
    ("rec barcode ss silver") are never read as a typed barcode."""
    if not text or not REC.search(text):
        return False, text
    cleaned = " ".join(REC.sub(" ", text).split())
    return True, cleaned or None


def scan(images: list[bytes], thorough: bool = False) -> list[str]:
    """Distinct codes decoded from the photos, left to right per photo.
    Linear barcodes and QR / DataMatrix labels (many brands print the item
    code as a QR). A QR that isn't a product code (a warranty card's URL) fails
    `clean` and is skipped. `thorough` also scans zoomed-in tiles, for small
    labels the whole-photo pass misses."""
    return [code for code, _ in scan_placed(images, thorough)]


def _tiles(w: int, h: int, cols: int = 4, rows: int = 2, overlap: float = 0.35):
    """Overlapping (left, top, right, bottom) boxes covering the photo."""
    tw, th = w / cols, h / rows
    for r in range(rows):
        for c in range(cols):
            yield (max(0, int(c * tw - tw * overlap)), max(0, int(r * th - th * overlap)),
                   min(w, int((c + 1) * tw + tw * overlap)), min(h, int((r + 1) * th + th * overlap)))


def scan_placed(images: list[bytes], thorough: bool = False) -> list[tuple[str, tuple[int, float, float]]]:
    """Distinct codes with where they sit: (code, (photo, x, y)) sorted photo
    by photo, then left to right, then top to bottom: the order the bot lists
    watches in."""
    try:
        import zxingcpp
        from PIL import Image
    except ImportError:  # decoder not installed: Claude's reading still applies
        log.warning("zxing-cpp / Pillow not installed, barcode scanning off")
        return []
    found: list[tuple[str, tuple[int, float, float]]] = []
    for n, data in enumerate(images):
        try:
            img = Image.open(io.BytesIO(data))
            img.load()
            gray = img.convert("L")
            hits = [(r.text, r.position.top_left.x, r.position.top_left.y)
                    for r in zxingcpp.read_barcodes(gray, formats=zxingcpp.BarcodeFormat.All)]
            if thorough:
                zoom = 2
                for box in _tiles(*gray.size):
                    tile = gray.crop(box)
                    tile = tile.resize((tile.width * zoom, tile.height * zoom), Image.LANCZOS)
                    hits += [(r.text, box[0] + r.position.top_left.x / zoom, box[1] + r.position.top_left.y / zoom)
                             for r in zxingcpp.read_barcodes(tile, formats=zxingcpp.BarcodeFormat.All)]
        except Exception as err:
            log.warning("Barcode scan failed on one photo: %s", err)
            continue
        seen_here: dict[str, tuple[float, float]] = {}
        for text, x, y in hits:
            code = clean(text)
            if code and code not in seen_here and all(code != c for c, _ in found):
                seen_here[code] = (x, y)
        for code, (x, y) in sorted(seen_here.items(), key=lambda kv: (kv[1][0], kv[1][1])):
            found.append((code, (n, x, y)))
    return found


def looks_mistyped(code: str | None) -> bool:
    """A GTIN-length number whose check digit is wrong (a typo, usually)."""
    return bool(code) and code.isdigit() and len(code) in (8, 12, 13, 14) and not gtin_ok(code)


def choose(scanned: list[str], claude_digits: str | None) -> tuple[str | None, bool, str | None]:
    """(barcode, unsure, note) for ONE item from what the photos gave."""
    if len(scanned) == 1:
        return scanned[0], False, None
    if len(scanned) > 1:
        return None, False, (f"several barcodes in the photos ({', '.join(scanned)}): "
                             "type the right one, e.g. \"barcode " + scanned[0] + "\"")
    digits = re.sub(r"\D", "", claude_digits or "")
    if digits and gtin_ok(digits):
        return digits, True, None  # read by eye, check digit fits: shown with ❓
    return None, False, None
