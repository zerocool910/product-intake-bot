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


class Scanned(list):
    """Codes in reading order, plus where each sits (single photo only):
    `points` = [(code, x, y)] with x, y as fractions (0-1) of the photo."""

    points: list[tuple[str, float, float]]

    def __init__(self, codes=(), points=()):
        super().__init__(codes)
        self.points = list(points)


def reading_order(points: list[tuple[str, float, float]]) -> list[tuple[str, float, float]]:
    """Order codes the way the items sit: a row left to right, a stack top to
    bottom, a grid row by row (each row left to right). Layout is judged by
    which way the codes spread more."""
    if len(points) < 2:
        return list(points)
    xs, ys = [p[1] for p in points], [p[2] for p in points]
    sx, sy = max(xs) - min(xs), max(ys) - min(ys)
    if sy >= 2 * sx:
        return sorted(points, key=lambda p: (p[2], p[1]))
    if sx >= 2 * sy:
        return sorted(points, key=lambda p: (p[1], p[2]))
    rows: list[list[tuple[str, float, float]]] = []
    for p in sorted(points, key=lambda p: p[2]):
        if rows and p[2] - rows[-1][-1][2] <= 0.3 * sy:
            rows[-1].append(p)
        else:
            rows.append([p])
    return [p for row in rows for p in sorted(row, key=lambda p: p[1])]


def assign_by_position(points: list[tuple[str, float, float]],
                       centres: list[tuple[float, float] | None]) -> list[str] | None:
    """One code per item: the assignment with the smallest total distance
    between each item's centre and its label (labels sit on the item's pack).
    None unless every item has a centre and there are as many codes as items
    (and not too many to try them all)."""
    from itertools import permutations
    n = len(centres)
    if n < 2 or n > 8 or len(points) != n or any(c is None for c in centres):
        return None
    best, best_cost = None, float("inf")
    for perm in permutations(range(n)):
        cost = sum((centres[i][0] - points[j][1]) ** 2 + (centres[i][1] - points[j][2]) ** 2
                   for i, j in enumerate(perm))
        if cost < best_cost:
            best, best_cost = perm, cost
    return [points[j][0] for j in best]


def scan(images: list[bytes], thorough: bool = False) -> Scanned:
    """Distinct codes decoded from the photos, in reading order per photo.
    Linear barcodes and QR / DataMatrix labels (many brands print the item
    code as a QR). A QR that isn't a product code (a warranty card's URL) fails
    `clean` and is skipped. `thorough` also scans zoomed-in tiles, for small
    labels the whole-photo pass misses."""
    placed = scan_placed(images, thorough)
    codes: list[str] = []
    for n in sorted({n for _, (n, _, _) in placed}):
        codes += [c for c, _, _ in reading_order([(c, x, y) for c, (m, x, y) in placed if m == n])]
    points = [(c, x, y) for c, (_, x, y) in placed] if len(images) == 1 else []
    return Scanned(codes, reading_order(points))


def _tiles(w: int, h: int, overlap: float = 0.35):
    """Overlapping (left, top, right, bottom) boxes covering the photo: more
    columns on a wide photo, more rows on a tall one."""
    cols, rows = (4, 2) if w >= h else (2, 4)
    tw, th = w / cols, h / rows
    for r in range(rows):
        for c in range(cols):
            yield (max(0, int(c * tw - tw * overlap)), max(0, int(r * th - th * overlap)),
                   min(w, int((c + 1) * tw + tw * overlap)), min(h, int((r + 1) * th + th * overlap)))


def scan_placed(images: list[bytes], thorough: bool = False) -> list[tuple[str, tuple[int, float, float]]]:
    """Distinct codes with where they sit: (code, (photo, x, y)), x and y as
    fractions of the photo's width and height. Unordered within a photo (see
    reading_order)."""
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
            w, h = gray.size
        except Exception as err:
            log.warning("Barcode scan failed on one photo: %s", err)
            continue
        seen_here: dict[str, tuple[float, float]] = {}
        for text, x, y in hits:
            code = clean(text)
            if code and code not in seen_here and all(code != c for c, _ in found):
                seen_here[code] = (x / w, y / h)
        for code, (x, y) in seen_here.items():
            found.append((code, (n, x, y)))
    return found


_LABEL_DIAL = {"BA": "black", "SL": "silver"}


def label_hints(code: str | None) -> tuple[str | None, str | None]:
    """What an Alexandre Christie label code says about its watch:
    ACF1007MDBSSBA -> ('Gents', 'black'); ACF1007LDBSSSL -> ('Ladies', 'silver').
    MD / LD after the model number is the gender, the last two letters the dial.
    Anything that doesn't fit -> None for that part."""
    m = re.search(r"\d{3,5}([ML])D", code or "")
    gender = {"M": "Gents", "L": "Ladies"}.get(m.group(1)) if m else None
    return gender, (_LABEL_DIAL.get(code[-2:]) if m else None)


def fit_to_labels(genders: list[str | None], dials: list[str | None], codes: list[str]) -> list[int]:
    """Order of `codes` (indices) that best agrees with each watch's gender and
    dial colour (as set by the caption); ties keep the given order."""
    from itertools import permutations
    n = len(codes)
    hints = [label_hints(c) for c in codes]

    def score(perm):
        pts = 0
        for i, j in enumerate(perm):
            g, d = hints[j]
            pts += (g is not None and genders[i] is not None and g == genders[i]) * 2
            pts += (d is not None and dials[i] is not None and d == (dials[i] or "").lower())
            pts -= (g is not None and genders[i] is not None and g != genders[i]) * 2
        return pts
    best = tuple(range(n))
    if n > 8:
        return list(best)
    for perm in permutations(range(n)):
        if score(perm) > score(best):
            best = perm
    return list(best)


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
